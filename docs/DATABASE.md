# MosaicAutoResponder — Database Schema Reference

> **Audience:** anyone reading, querying, migrating, or extending the data model.
> Every table, every column, every constraint — and *why* each exists. For how the
> data is produced and consumed see [`CODEBASE.md`](CODEBASE.md); for the API that
> surfaces it see [`API.md`](API.md).
>
> **Engine:** PostgreSQL · **ORM:** SQLAlchemy 2.0 · **Migrations:** Alembic.
> Models: `packages/db/models.py`. Queries: `packages/db/repositories/*`.

---

## Table of contents

1. [Design philosophy](#1-design-philosophy)
2. [Entity-relationship diagram](#2-entity-relationship-diagram)
3. [The four reliability constraints](#3-the-four-reliability-constraints-the-ones-that-matter)
4. [Tables](#4-tables)
   - [`mailboxes`](#mailboxes) · [`email_messages`](#email_messages) ·
     [`leads`](#leads) · [`lead_events`](#lead_events) ·
     [`classifications`](#classifications) · [`outbound_messages`](#outbound_messages) ·
     [`scheduled_jobs`](#scheduled_jobs)
5. [Enumerated vocabularies & CHECK constraints](#5-enumerated-vocabularies--check-constraints)
6. [Indexes & why](#6-indexes--why)
7. [Migrations](#7-migrations)
8. [A lead's life in rows](#8-a-leads-life-in-rows-worked-example)
9. [Common query patterns](#9-common-query-patterns)

---

## 1. Design philosophy

The schema is graded on capturing every stage for analysis, being logical, and
separating concerns. Four principles drive it:

1. **Postgres is the source of truth.** Correctness must never depend on the broker
   (Redis) or any in-memory state. So the dedup ledger, the outbox of pending sends,
   the schedule of future jobs, and the locks all live *here*. Restart every other
   process and nothing is lost or double-sent.

2. **State and audit are separate.** `leads` holds the *current* state (one row per
   conversation). `lead_events` is an **append-only** audit log of everything that
   ever happened. You can reconstruct the whole story from events; you can read the
   current state in one row. Neither is derivable cheaply from the other, so we keep
   both — this is the strongest part of the design and what makes the system
   *explainable* in a demo.

3. **Constraints encode the business rules.** "Process a message once," "one lead
   per thread," "each automated stage fires at most once," "one pending job per
   type" — these are not application checks that can be raced; they are **database
   constraints** that make the wrong state impossible.

4. **The vocabulary is enforced.** `status`, `send_status`, and job `status` are
   constrained to their canonical value sets by CHECK constraints, so a typo or a
   drifting enum can't silently corrupt the funnel.

> **Identity & idempotency model (read this once):** dedup is keyed on the
> **message** (`mailbox_id + provider_message_id`); a **lead** is keyed on the
> **thread** (`mailbox_id + provider_thread_id`); a **person** (email address) is
> deliberately *not* a key — there is no cross-thread or cross-mailbox person
> matching (an explicit non-goal). See [`CODEBASE.md` §3.7](CODEBASE.md#37-no-post-validation-no-cross-mailbox-dedup-no-full-crm).

---

## 2. Entity-relationship diagram

```mermaid
erDiagram
    MAILBOXES ||--o{ EMAIL_MESSAGES : "receives/sends"
    MAILBOXES ||--o{ LEADS : "owns"
    MAILBOXES ||--o{ OUTBOUND_MESSAGES : "sends via"
    LEADS ||--o{ LEAD_EVENTS : "audited by"
    LEADS ||--o{ CLASSIFICATIONS : "judged by"
    LEADS ||--o{ OUTBOUND_MESSAGES : "queues"
    LEADS ||--o{ SCHEDULED_JOBS : "schedules"
    EMAIL_MESSAGES ||--o{ CLASSIFICATIONS : "classified as"
    EMAIL_MESSAGES ||--o{ LEAD_EVENTS : "referenced by"

    MAILBOXES {
        uuid id PK
        string provider "gmail"
        string email_address
        string token_path "per-inbox OAuth (multi-inbox)"
        string last_history_id "reconcile cursor"
        timestamp watch_expiration_at
    }
    EMAIL_MESSAGES {
        uuid id PK
        uuid mailbox_id FK
        string provider_message_id "UNIQUE with mailbox_id"
        string provider_thread_id
        string direction "inbound|outbound"
        text raw_body
        text cleaned_body "parsed latest reply"
    }
    LEADS {
        uuid id PK
        uuid mailbox_id FK
        string provider_thread_id "UNIQUE with mailbox_id"
        string status "CHECK: 9 values"
        string stop_reason
        bool whatsapp_present
        bool address_present
        int followup_count
        int automated_message_count
        timestamp next_followup_at
        bool requires_human_review
        string crm_sync_status
        int version "optimistic lock"
    }
    LEAD_EVENTS {
        uuid id PK
        uuid lead_id FK
        string event_type
        string old_status
        string new_status
        string reason
        uuid message_id FK
        jsonb metadata
        timestamp created_at "append-only"
    }
    CLASSIFICATIONS {
        uuid id PK
        uuid message_id FK
        uuid lead_id FK
        string intent
        float confidence
        string model_provider
        string model_name
        string prompt_version
        jsonb extracted_json
    }
    OUTBOUND_MESSAGES {
        uuid id PK
        uuid lead_id FK
        uuid mailbox_id FK
        string stage "UNIQUE with lead_id"
        string idempotency_key "UNIQUE"
        string send_status "CHECK: pending|sent|failed"
        int attempts
        text body
    }
    SCHEDULED_JOBS {
        uuid id PK
        uuid lead_id FK
        string job_type "followup_check|closure_check"
        timestamp run_at
        string status "CHECK; partial-UNIQUE while pending"
        timestamp locked_at "reaper lease"
        int attempts
    }
```

Seven tables. `mailboxes` is the root; `leads` is the hub (one per thread);
`lead_events` is the audit spine; `outbound_messages` and `scheduled_jobs` are the
reliability spine.

---

## 3. The four reliability constraints (the ones that matter)

If you remember nothing else about this schema, remember these four — they are what
make the system robust under retries, crashes, and concurrency.

| Constraint | Table | Guarantees |
|---|---|---|
| `UNIQUE(mailbox_id, provider_message_id)` — `uq_inbox_dedup` | `email_messages` | **Each inbound email is processed once.** Reprocessing (Pub/Sub redelivery, overlapping pullers, recovery polls) is a no-op. |
| `UNIQUE(mailbox_id, provider_thread_id)` — `uq_one_lead_per_thread` | `leads` | **One lead per conversation.** No two lifecycles on one Gmail thread, even under a concurrent first-message race. |
| `UNIQUE(lead_id, stage)` — `uq_outbox_lead_stage` | `outbound_messages` | **Each automated stage fires at most once.** Stage-1 and Stage-2 cannot be double-sent under relay retries. Enforces "max 2 automated messages." |
| `UNIQUE(lead_id, job_type) WHERE status='pending'` — `uq_one_pending_job_per_lead_type` (partial) | `scheduled_jobs` | **No double-scheduling.** A lead can't have two pending follow-up checks. The partial predicate lets *completed* jobs of the same type coexist (history). |

These pair with the **per-lead advisory lock** (`pg_advisory_xact_lock(lead_id)`,
not a stored object — a runtime lock) that serializes the inbound processor against
the sweeper. Constraints prevent bad *state*; the lock prevents concurrent *mutation*.

---

## 4. Tables

Every table carries `created_at`; mutable tables also carry `updated_at`
(`TimestampMixin`). UUID primary keys (`id`) are generated app-side
(`uuid4`). Below, each non-obvious column is annotated with *why it exists*.

---

### `mailboxes`

One row per connected Gmail account (the 3 inboxes — and more later). The root of
ownership.

| Column | Type | Null | Why it exists |
|---|---|---|---|
| `id` | UUID PK | no | Stable internal id (the `mailbox_id` every other table and port method carries). |
| `provider` | varchar(50) | no | `gmail` now; the seam for `outlook`/`imap` later. |
| `email_address` | varchar(320) | no | The mailbox address; how a Pub/Sub notification (`emailAddress`) is matched to a row. |
| `display_name` | varchar(255) | yes | Human label for ops. |
| `is_active` | bool | no (def true) | The scheduler renews watches only for active mailboxes; lets you retire one without deleting history. |
| `last_history_id` | varchar(64) | yes | **The reconcile cursor.** `history.list` walks forward from here; advanced after each reconcile. Re-baselined from `users.getProfile` after a reset. |
| `watch_expiration_at` | timestamptz | yes | When the Gmail `users.watch` expires (7-day max). The daily renewal job uses it. |
| `token_path` | varchar(512) | yes | **Per-mailbox OAuth token file** — the key to the multi-inbox runtime. One process serves all 3 inboxes because each row points at its own token. NULL falls back to `GMAIL_TOKEN_PATH`. *(Added 2026-06-11; migration `c7d2e91a4b3f`.)* |

---

### `email_messages`

Every inbound and outbound message — the **dedup ledger** and the raw audit of what
was received/sent.

| Column | Type | Null | Why it exists |
|---|---|---|---|
| `id` | UUID PK | no | |
| `mailbox_id` | UUID FK→mailboxes | no | Which inbox. |
| `provider_message_id` | varchar(255) | no | Gmail's message id. **`UNIQUE(mailbox_id, provider_message_id)` = the dedup guarantee.** |
| `provider_thread_id` | varchar(255) | no | Gmail thread id → links to the lead. |
| `sender_email` | varchar(320) | yes | Who sent it (for inbound, the creator). |
| `sender_name` | varchar(255) | yes | Display name. |
| `subject` | text | yes | |
| `raw_body` | text | yes | The full received body (kept for audit/debug). |
| `cleaned_body` | text | yes | The **parsed latest reply only** — what the extractor/classifier actually saw. Storing both raw and cleaned makes "why did it classify this way?" answerable. |
| `received_at` | timestamptz | yes | Gmail `internalDate`. |
| `direction` | varchar(10) | no | `inbound` / `outbound` — one table for both sides of the conversation. |

---

### `leads`

The hub: **one row per conversation (thread)**, holding current state. This is the
table the state machine mutates and the admin API lists.

| Column | Type | Null | Why it exists |
|---|---|---|---|
| `id` | UUID PK | no | |
| `mailbox_id` | UUID FK | no | Which inbox owns it. |
| `provider_thread_id` | varchar(255) | no | The Gmail thread. **`UNIQUE(mailbox_id, provider_thread_id)` = one lead per thread.** |
| `creator_email` | varchar(320) | yes | The creator (for CRM payload + display). |
| `creator_name` | varchar(255) | yes | |
| `status` | varchar(40) | no (def `new`) | The lifecycle state. **CHECK-constrained to the 9 canonical values.** Indexed. |
| `stop_reason` | varchar(60) | yes | *Why* it stopped — orthogonal to status, for the funnel. |
| `whatsapp_present` | bool | no | Detail captured? Drives the goal ("get both"). Merged into the decision so a partial lead can later complete. |
| `address_present` | bool | no | As above for address. |
| `whatsapp_raw` | text | yes | The contact exactly as the creator wrote it (no validation — stored as-is). |
| `whatsapp_normalized` | varchar(32) | yes | Digits-only (+country) form, for later matching/CRM. |
| `address_raw` | text | yes | The captured address line(s) — **only the matching lines**, never the whole reply (a hardening fix). |
| `followup_count` | int | no (def 0) | How many follow-ups sent (max 1). |
| `automated_message_count` | int | no (def 0) | Stage-1 + follow-ups (max 2). The budget counter; also the "is this lead engaged?" signal. |
| `last_inbound_message_at` | timestamptz | yes | Used to detect "creator replied since our last message" at sweep time (race guard). |
| `last_outbound_message_at` | timestamptz | yes | The other half of that comparison. |
| `next_followup_at` | timestamptz | yes | When the scheduled follow-up will fire (also surfaced in the API). Indexed. |
| `requires_human_review` | bool | no | The human-handoff flag — **sticky** (a later automated transition never clears it). |
| `crm_sync_status` | varchar(20) | no (def `not_required`) | `not_required` / `pending` / `synced` / `failed` — the CRM seam without a real CRM. |
| `crm_lead_id` | varchar(255) | yes | The id the (mock) CRM returned. |
| `crm_synced_at` | timestamptz | yes | When. |
| `version` | int | no (def 1) | SQLAlchemy optimistic-lock column (`version_id_col`). Belt-and-braces alongside the advisory lock. |
| `retention_delete_at` | timestamptz | yes | When this lead may be purged (set on terminal status if retention is enabled). Data-retention seam. |

---

### `lead_events`

The **append-only audit trail** — the single most important table for "track the
entire flow." Never updated, only inserted.

| Column | Type | Null | Why it exists |
|---|---|---|---|
| `id` | UUID PK | no | |
| `lead_id` | UUID FK→leads | no | The lead this event belongs to. Indexed with `created_at` for fast ordered timelines. |
| `event_type` | varchar(60) | no | What happened — from the `EventType` vocabulary (see §5). |
| `old_status` | varchar(40) | yes | Status before (for transitions). |
| `new_status` | varchar(40) | yes | Status after. |
| `reason` | varchar(60) | yes | Stop/decision reason where relevant. |
| `message_id` | UUID FK→email_messages | yes | The triggering message, when there is one. |
| `metadata` | JSONB | yes | Free-form context — intent + confidence, stage, scheduled run_at, label applied, CRM payload, error. Mapped in Python as `event_metadata` (the column is literally named `metadata`). |
| `created_at` | timestamptz | no | When — the timeline order. |

> **Why JSONB metadata rather than wide columns?** Events are heterogeneous
> (a classification event carries intent+confidence; a schedule event carries a
> run_at; an error event carries a message). A single JSONB column keeps the table
> narrow and lets new event types add context without a migration — while the
> typed columns (`event_type`, statuses, `reason`) stay queryable for the funnel.

---

### `classifications`

One row per time a reply was classified — the model's verdict, kept for
traceability and future A/B analysis.

| Column | Type | Null | Why it exists |
|---|---|---|---|
| `id` | UUID PK | no | |
| `message_id` | UUID FK | yes | The message classified. |
| `lead_id` | UUID FK | yes | Denormalized for easy per-lead lookup. |
| `intent` | varchar(40) | no | The `Intent` enum value. |
| `confidence` | float | yes | Drives the confidence gate; stored for analysis. |
| `model_provider` | varchar(40) | yes | `rule_based` / `openai` / `mock` — *which layer actually decided* (proves the hybrid short-circuit, e.g. a rule hit shows `rule_based` with no API cost). |
| `model_name` | varchar(80) | yes | e.g. `gpt-4o-mini`, `keyword_v1`. |
| `prompt_version` | varchar(20) | yes | Versioned prompt → reproducible A/B. |
| `whatsapp_present` | bool | yes | The model's contact read (separate from the rule extractor's). |
| `address_present` | bool | yes | As above. |
| `extracted_json` | JSONB | yes | The full raw model output + extracted contact — the complete record of what the model said. |

---

### `outbound_messages`

**The transactional OUTBOX.** A send is written here (status `pending`) in the same
transaction as the state change; a relay then performs the real Gmail send and marks
it `sent`. This table is why sends are idempotent.

| Column | Type | Null | Why it exists |
|---|---|---|---|
| `id` | UUID PK | no | |
| `lead_id` | UUID FK | no | The lead. |
| `mailbox_id` | UUID FK | no | The sending inbox. |
| `stage` | varchar(40) | no | `stage_1_initial` / `stage_2_followup_1`. **`UNIQUE(lead_id, stage)` = each stage at most once.** |
| `idempotency_key` | varchar(120) | no | `"{lead_id}:{stage}"`. **`UNIQUE` — a second, redundant safety net** against duplicate enqueue. |
| `provider_message_id` | varchar(255) | yes | Set after the real send (Gmail's id for our sent message). |
| `provider_thread_id` | varchar(255) | yes | The thread we replied into. |
| `template_key` | varchar(80) | yes | Which template (e.g. `INITIAL_MISSING_DETAILS`) — for audit/A-B. |
| `template_version` | varchar(20) | yes | Versioned copy. |
| `body` | text | yes | The exact rendered text sent. |
| `send_status` | varchar(20) | no (def `pending`) | `pending` → `sent` → `failed`. **CHECK-constrained.** The relay drives this. |
| `sent_at` | timestamptz | yes | When the real send succeeded. |
| `error_message` | text | yes | Last send error (for retry/diagnosis). |
| `attempts` | int | no (def 0) | Send attempts; after `max_send_attempts` the row is dead-lettered (lead → `failed`). |

```mermaid
stateDiagram-v2
    [*] --> pending : enqueued in the state-change tx
    pending --> sent : relay → Gmail accepted (own tx)
    pending --> pending : transient failure, attempts++ (retried)
    pending --> failed : attempts ≥ max_send_attempts (dead-letter)
    sent --> [*]
    failed --> [*]
```

---

### `scheduled_jobs`

The scheduler's source of truth — the future work (the +1-day follow-up and
closure checks).

| Column | Type | Null | Why it exists |
|---|---|---|---|
| `id` | UUID PK | no | |
| `lead_id` | UUID FK | no | The lead this job acts on. |
| `job_type` | varchar(30) | no | `followup_check` / `closure_check`. **Partial-UNIQUE with `lead_id` while `pending`** = no double-scheduling. |
| `run_at` | timestamptz | no | When it becomes due. The sweeper selects `run_at <= now`. Indexed with `status`. |
| `status` | varchar(20) | no (def `pending`) | `pending` → `running` → `completed` / `failed` / `cancelled`. **CHECK-constrained.** |
| `locked_at` | timestamptz | yes | Set when a worker claims the job (→ `running`). **The reaper lease:** a `running` job whose `locked_at` is older than `job_lease_seconds` is reclaimed — so a crashed worker never silently loses a follow-up. |
| `attempts` | int | no (def 0) | Run attempts; after `max_job_attempts` → dead-letter. |
| `last_error` | text | yes | Last failure, for diagnosis. |

```mermaid
stateDiagram-v2
    [*] --> pending : scheduled (run_at = now + delay)
    pending --> running : claim_due (FOR UPDATE SKIP LOCKED, locked_at set)
    running --> completed : decision applied
    running --> pending : transient failure → retry (backoff)
    running --> failed : attempts ≥ max (dead-letter)
    running --> pending : LEASE EXPIRED → reaper reclaims (crashed worker)
    completed --> [*]
    failed --> [*]
```

---

## 5. Enumerated vocabularies & CHECK constraints

The string columns are constrained to canonical value sets (defined in
`packages/core/domain/enums.py`; DB-enforced where marked). This is what keeps the
funnel honest.

| Column | Allowed values | DB-enforced? |
|---|---|---|
| `leads.status` | `new`, `awaiting_details`, `followup_sent`, `details_complete`, `partial_details`, `needs_human`, `closed_no_response`, `not_interested`, `failed` | ✅ `ck_leads_status_canonical` |
| `outbound_messages.send_status` | `pending`, `sent`, `failed` | ✅ `ck_outbox_send_status_canonical` |
| `scheduled_jobs.status` | `pending`, `running`, `completed`, `failed`, `cancelled` | ✅ `ck_jobs_status_canonical` |
| `leads.stop_reason` | `details_already_present`, `whatsapp_received`, `address_received`, `both_details_received`, `creator_replied_after_followup`, `clarification_requires_human`, `creator_requested_email_only`, `not_interested`, `max_followup_reached_no_response`, `api_failure` | app-level (orthogonal label) |
| `email_messages.direction` | `inbound`, `outbound` | app-level |
| `classifications.intent` | `INTERESTED_MISSING_DETAILS`, `DETAILS_PRESENT`, `NOT_INTERESTED`, `CLARIFICATION_QUESTION`, `CONTINUE_ON_EMAIL`, `IRRELEVANT_OR_SPAM`, `UNKNOWN` | app-level |
| `lead_events.event_type` | `INBOUND_REPLY_RECEIVED`, `INTENT_CLASSIFIED`, `CONTACT_EXTRACTED`, `INITIAL_REPLY_SENT`, `FOLLOWUP_SCHEDULED`, `FOLLOWUP_SENT`, `AUTOMATION_STOPPED`, `THREAD_MARKED_READ`, `THREAD_MARKED_UNREAD`, `LABEL_APPLIED`, `CRM_SYNC_ATTEMPTED`, `CRM_SYNC_FAILED`, `ERROR` | app-level |

> The three lifecycle/queue columns are DB-CHECK-enforced because a bad value there
> would corrupt behaviour or analytics. The descriptive vocabularies
> (`stop_reason`, `intent`, `event_type`) are application-enforced — they're labels,
> and keeping them flexible lets new reasons/events land without a migration.

---

## 6. Indexes & why

| Index | Columns | Why |
|---|---|---|
| `uq_inbox_dedup` (unique) | `email_messages(mailbox_id, provider_message_id)` | Dedup + the lookup `messages.exists` does on every ingest. |
| `ix_email_messages_thread` | `email_messages(mailbox_id, provider_thread_id)` | Fetch a thread's messages quickly. |
| `uq_one_lead_per_thread` (unique) | `leads(mailbox_id, provider_thread_id)` | One lead per thread + the get-or-create lookup. |
| `ix_leads_status` | `leads(status)` | The admin API filters by status (`GET /leads?status=`) and the funnel groups by it. |
| `ix_leads_next_followup` | `leads(next_followup_at)` | Find leads due for follow-up. |
| `uq_outbox_lead_stage` (unique) | `outbound_messages(lead_id, stage)` | Stage-once guarantee. |
| `uq_outbox_idempotency` (unique) | `outbound_messages(idempotency_key)` | Second safety net on enqueue. |
| `uq_one_pending_job_per_lead_type` (partial unique) | `scheduled_jobs(lead_id, job_type) WHERE status='pending'` | No double-scheduling; completed jobs of the same type still allowed. |
| `ix_scheduled_jobs_due` | `scheduled_jobs(run_at, status)` | The sweeper's hot query: due pending jobs. |
| `ix_lead_events_lead` | `lead_events(lead_id, created_at)` | Ordered per-lead timeline (the API + debug surface). |

---

## 7. Migrations

Alembic, in `packages/db/migrations/`. The DB URL comes from `Settings`
(config-driven) and the ORM metadata is the autogenerate target.

| Revision | What it does |
|---|---|
| `b5aeb4f07fa6` *(initial)* | All 7 tables and every reliability constraint/index in §3 and §6. |
| `c7d2e91a4b3f` | Adds `mailboxes.token_path` (multi-inbox runtime) and the three status **CHECK constraints** (`leads.status`, `scheduled_jobs.status`, `outbound_messages.send_status`). |

```bash
alembic upgrade head        # apply
alembic check               # confirm models match the DB (no drift)
alembic revision --autogenerate -m "..."   # author a new one after a model change
```

> **Discipline:** the models are the source; migrations are generated and reviewed.
> After any change to `models.py`, autogenerate a migration and run `alembic check`
> until it reports no drift. The test fixtures build the test DB directly from the
> models, so a missing migration would still pass tests but fail `alembic check` —
> always run both.

---

## 8. A lead's life in rows (worked example)

Flow A — interested, then silent — and the rows it writes:

| Step | `leads` | `email_messages` | `outbound_messages` | `scheduled_jobs` | `lead_events` (appended) |
|---|---|---|---|---|---|
| Creator: "Interested!" | insert, `status=new`→`awaiting_details`, `automated_message_count=1` | +1 inbound | +1 `stage_1_initial` `pending`→`sent` | +1 `followup_check` `pending` | `INBOUND_REPLY_RECEIVED`, `INTENT_CLASSIFIED`, `FOLLOWUP_SCHEDULED`, `INITIAL_REPLY_SENT`, `THREAD_MARKED_READ`, `LABEL_APPLIED` |
| +1d, silent → Stage-2 | `status=followup_sent`, `followup_count=1`, `automated_message_count=2` | +1 outbound | +1 `stage_2_followup_1` `sent` | followup_check→`completed`; +1 `closure_check` `pending` | `FOLLOWUP_SENT`, `THREAD_MARKED_READ`, `LABEL_APPLIED` |
| +1d, silent → close | `status=closed_no_response`, `stop_reason=max_followup_reached_no_response` | — | — | closure_check→`completed` | `AUTOMATION_STOPPED`, `THREAD_MARKED_UNREAD`, `LABEL_APPLIED` |

At the end, the lead's *current* state is one row; its *entire history* is
reconstructable from `lead_events` in order. That duality is the point.

---

## 9. Common query patterns

```sql
-- The analytics funnel (what GET /analytics/funnel runs)
SELECT status, count(*) FROM leads GROUP BY status;
SELECT stop_reason, count(*) FROM leads GROUP BY stop_reason;

-- Due jobs the sweeper claims (simplified; real one uses FOR UPDATE SKIP LOCKED)
SELECT * FROM scheduled_jobs
WHERE status = 'pending' AND run_at <= now()
ORDER BY run_at LIMIT 50;

-- Reaper: jobs orphaned by a crashed worker (lease expired)
SELECT * FROM scheduled_jobs
WHERE status = 'running' AND locked_at <= now() - interval '600 seconds';

-- Dedup check (every ingest)
SELECT 1 FROM email_messages
WHERE mailbox_id = :mb AND provider_message_id = :mid;

-- One lead's full timeline (what GET /leads/{id} renders)
SELECT event_type, old_status, new_status, reason, metadata, created_at
FROM lead_events WHERE lead_id = :id ORDER BY created_at;

-- Leads needing a human, newest first (operator queue)
SELECT id, creator_email, stop_reason, created_at
FROM leads WHERE status = 'needs_human' ORDER BY created_at DESC;
```

---

*When you change the schema: edit `packages/db/models.py`, autogenerate a migration,
run `alembic check`, update this file (table + the ER diagram + constraints/indexes
as needed), and add a line to the decision timeline in
[`CODEBASE.md` §16](CODEBASE.md#16-decision-timeline--what-changed-and-why).*
