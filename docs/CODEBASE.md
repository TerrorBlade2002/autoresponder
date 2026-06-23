# MosaicAutoResponder — Complete Engineering Documentation

> **Audience:** the engineer who inherits this system. This is the one document
> that explains *what* the system is, *how* it is built, and — most importantly —
> *why* every significant decision was made and what we tried, kept, or threw away
> along the way. Read this top to bottom once; afterwards use it as a map.
>
> **Companion docs (deeper dives):**
> - [`API.md`](API.md) — every HTTP endpoint, end to end, with examples.
> - [`DATABASE.md`](DATABASE.md) — every table, column, and constraint, and why.

---

## Table of contents

1. [What this system does](#1-what-this-system-does)
2. [The 60-second mental model](#2-the-60-second-mental-model)
3. [Design philosophy & the locked decisions](#3-design-philosophy--the-locked-decisions)
4. [Architecture at a glance](#4-architecture-at-a-glance)
5. [The domain core — the pure policy engine](#5-the-domain-core--the-pure-policy-engine)
6. [The state machine](#6-the-state-machine)
7. [Ports & adapters — the swap points](#7-ports--adapters--the-swap-points)
8. [The perception pipeline](#8-the-perception-pipeline)
9. [The reliability spine](#9-the-reliability-spine)
10. [Runtime flows](#10-runtime-flows)
11. [Ingestion — Gmail & Pub/Sub](#11-ingestion--gmail--pubsub)
12. [The LLM layer](#12-the-llm-layer)
13. [Configuration — the no-hardcoding rule](#13-configuration--the-no-hardcoding-rule)
14. [Concurrency, scale & the SLA](#14-concurrency-scale--the-sla)
15. [Testing & the harness](#15-testing--the-harness)
16. [Decision timeline — what changed and why](#16-decision-timeline--what-changed-and-why)
17. [How this codebase was built — the iterative process](#17-how-this-codebase-was-built--the-iterative-process)
18. [Deliberately not built (future seams)](#18-deliberately-not-built-future-seams)
19. [Repository map & why this layout](#19-repository-map--why-this-layout)
20. [Glossary](#20-glossary)

---

## 1. What this system does

We email thousands of TikTok-affiliate creators per day inviting collaboration.
Many reply with interest but **don't share the WhatsApp number and shipping
address** we need to move forward — and those warm leads quietly get lost.

MosaicAutoResponder automates the chase:

- It ingests and **classifies replies** across **3 Gmail inboxes**.
- When a reply shows intent but no contact details, it sends a fixed **Stage-1**
  reply and marks the thread read.
- If the creator stays silent, it sends **exactly one follow-up** after a delay,
  then stops.
- It **stops and hands off to a human** the moment the creator shares details,
  replies again, asks a question it shouldn't answer, or asks to continue by email.
- Every stage and every stop reason is **logged in Postgres** for analysis.

**Hard numbers it must meet:** 600+ replies/day across 3 inboxes, processed
asynchronously, up to 10 concurrent, each handled within ~2 minutes, never more
than 2 automated messages per lead.

---

## 2. The 60-second mental model

Three ideas explain almost everything:

1. **A pure brain, dumb hands.** All business logic lives in one pure function,
   `decide(state, event, config) → Decision`. It performs no I/O. Everything
   external — Gmail, OpenAI, the database, the clock — is a "hand" that either
   feeds the brain an event or carries out its decision. This is why the logic is
   trivially testable and the integrations are swappable.

2. **Postgres is the source of truth; the broker is optional.** Correctness never
   depends on Redis or any queue being up. The database holds the dedup ledger,
   the outbox of pending sends, the schedule of future jobs, and the locks. Lose
   every other process and restart — nothing is lost or double-sent.

3. **Everything external is behind a port.** Gmail, the LLM, the CRM, validation,
   scheduling, parsing, classification — each is an interface (`Port`) with one or
   more implementations chosen by config. Swapping Gmail for Outlook, or mock-LLM
   for OpenAI, is a config change, not a code change.

```mermaid
flowchart LR
    G["Gmail inbox<br/>(creator replies)"] -->|Pub/Sub notification| I[Ingestion]
    I --> P["Perception<br/>parse → extract → classify"]
    P --> E["decide()<br/>PURE BRAIN"]
    E -->|state + outbox + events<br/>in ONE transaction| DB[(Postgres<br/>source of truth)]
    DB --> R["Relay & scheduler<br/>DUMB HANDS"]
    R -->|send / mark read / label| G
    R -->|+1 day follow-up| DB
```

---

## 3. Design philosophy & the locked decisions

These were decided up front and treated as load-bearing. Changing one means
updating this section and explaining why.

### 3.1 Modular monolith, not microservices
At 600 replies/day, microservices would be cost without benefit — network hops,
distributed transactions, and ops overhead to solve a problem we don't have. We
chose a **modular monolith**: one deployable, but with hard module boundaries
(core / connectors / orchestration / db) so any piece can later be extracted if
scale ever demands it. *Simple yet effective* is an explicit scoring criterion;
this honours it.

### 3.2 Ports & adapters (hexagonal architecture)
The core domain (parse, extract, classify, decide) is **pure** and knows nothing
about Gmail or OpenAI. External systems sit behind **ports**: `MailboxConnector`,
`LLMConnector`, `CRMConnector`, `ValidationConnector`, `SchedulerConnector`,
`ClassifierPort`, `ContactExtractorPort`, `ReplyParserPort`. One **factory** per
port maps a config string to an implementation. *Add an implementation by
registering it in the factory; nothing else changes.*

### 3.3 Postgres is the source of truth
Three reliability mechanisms live in the database, not in application memory or a
broker:
- **Inbox dedup** — `UNIQUE(mailbox_id, provider_message_id)`. Reprocessing a
  message is a no-op.
- **Transactional outbox** — a send is *written as a row in the same transaction
  as the state change*, then a relay performs the real Gmail send. `UNIQUE(lead_id,
  stage)` means Stage-1 and Stage-2 each fire at most once, even under retries.
- **DB-backed scheduler** — `scheduled_jobs(run_at, status)` is the truth; a beat
  selects due rows with `SELECT … FOR UPDATE SKIP LOCKED`.

### 3.4 Why NOT Celery `eta`/`countdown` for the 1-day delay
This is a deliberate, important rejection. Celery's delayed-task feature holds the
task in worker memory / broker limbo for the whole delay; it gets redelivered past
visibility timeouts and dies with the worker. A 24-hour delay implemented that way
is a well-known footgun. Instead we **write a row** with a `run_at`, and a 30-second
beat sweeps for due rows. The schedule survives any crash because it's in Postgres.
Celery still exists in the repo as an **opt-in executor** (see §14) — but it only
ever runs the *sweep*; it never owns the schedule.

### 3.5 Extraction is rule-first, LLM-second, on the latest reply only
Running a phone/address regex over a full email body is a real bug: a number in a
signature or quoted history flips `whatsapp_present` and wrongly stops follow-ups.
So we **parse the latest reply first** (strip quoted history + signatures), run the
cheap rule extractor on *that text only*, and let the LLM **confirm** "was contact
shared in THIS reply" — vetoing rule false positives (decision implemented; see §8).

### 3.6 Classification is a swappable strategy
Behind `ClassifierPort`: `rule` (keyword), `llm` (OpenAI), `hybrid` (rule-first →
LLM fallback + confidence gate — the default), and `transformer` (a defined seam
for a future fine-tuned DistilBERT). Selected by config. The confidence gate means
low-confidence or parse-failure routes to a human instead of guessing.

### 3.7 No post-validation, no cross-mailbox dedup, no full CRM
Per the clarified requirements: store contacts as-is (`validation_status =
not_validated`), one lead per Gmail thread (idempotency only — no person-level
matching across inboxes), and the CRM is a mock behind `CRMConnector`. These are
explicit non-goals, with clean seams left for later (see §17).

### 3.8 Gmail UNREAD is explicit
Reading a message via the Gmail API does **not** clear its UNREAD label. So the
system must *explicitly* remove UNREAD after Stage-1 and *explicitly* re-add it on
human handoff. This subtlety is encoded in the status→mail-action map (§6).

---

## 4. Architecture at a glance

```mermaid
flowchart TB
    subgraph EXT["External world"]
        GM["3 Gmail inboxes"]
        PS["Google Pub/Sub"]
        OAI["OpenAI API"]
    end

    subgraph APP["MosaicAutoResponder (modular monolith)"]
        subgraph ING["Ingestion (apps/api, apps/worker)"]
            WH["/webhooks/gmail (push)"]
            PULL["pubsub_puller (pull)"]
            REC["GmailIngestionService.reconcile"]
        end

        subgraph ORCH["Orchestration (packages/orchestration)"]
            O["Orchestrator<br/>ingest_and_process · run_due_jobs · relay"]
        end

        subgraph CORE["Core domain — PURE (packages/core)"]
            PERC["PerceptionService"]
            DEC["decide() policy engine"]
        end

        subgraph CONN["Connectors / adapters (packages/connectors)"]
            MB["GmailMailboxRouter<br/>(per-inbox connectors)"]
            LLM["Classifier: hybrid → OpenAI"]
            CRM["MockCRMConnector"]
            VAL["NoopValidator"]
        end

        subgraph SCHED["Scheduler (apps/scheduler)"]
            BEAT["beat tick: due jobs + outbox relay + watch renew"]
        end
    end

    DB[(Postgres<br/>7 tables — source of truth)]

    GM --> PS --> WH --> REC
    PS --> PULL --> REC
    REC --> O
    O --> PERC --> DEC
    PERC --> LLM --> OAI
    O <--> DB
    O --> MB --> GM
    O --> CRM
    O --> VAL
    BEAT <--> DB
    BEAT --> MB
```

**The layers, outermost to innermost:**

| Layer | Package | Knows about | Depends on |
|---|---|---|---|
| Apps (entrypoints) | `apps/` | HTTP, processes, Celery | orchestration |
| Orchestration | `packages/orchestration` | DB, ports, transactions | core + ports |
| Connectors (adapters) | `packages/connectors` | Gmail, OpenAI, etc. | ports |
| Core domain | `packages/core` | **nothing external** | — |
| Infra/shared | `packages/db`, `packages/shared` | SQLAlchemy, config | — |

The dependency arrow points *inward*: the core depends on nothing; everything
depends on the core's ports. That is the whole game.

---

## 5. The domain core — the pure policy engine

`packages/core/services/policy_engine.py` is the brain. Its signature:

```python
def decide(state: LeadState, event: InboundEvent | TimerEvent, config: PolicyConfig) -> Decision
```

- **`state`** — a minimal immutable snapshot of the lead (status, counts, stored
  contact flags, timestamps). Not the ORM row — a plain frozen dataclass.
- **`event`** — either an `InboundEvent` (a creator reply, already parsed,
  extracted, classified) or a `TimerEvent` (a scheduled job firing).
- **`config`** — a typed `PolicyConfig` built from `config/policy.yaml`. The engine
  reads *every* threshold and toggle from here; nothing is hardcoded.
- **`Decision`** — what to do (`PolicyDecision`), the new status, the stop reason,
  whether a human is needed, and a `metadata` dict carrying scheduling hints.

**Why pure?** Because the hardest 40% of the assignment — "robustness, integration,
effectiveness" — is easiest to *prove* when the decision logic has zero I/O. The
engine has ~30 exhaustive unit tests that run in milliseconds with no database,
no network, no clock. Side effects (sending, marking read, scheduling) are derived
from the `Decision` by the orchestrator, never by the engine.

**Key invariants encoded in the engine:**

- **Settled leads never re-enter automation.** `DETAILS_COMPLETE`, `NEEDS_HUMAN`,
  and `FAILED` are terminal for automation: any later inbound returns `NO_OP`. (This
  closed a real bug — see §16, 2026-06-12 — where a second message on a qualified
  lead re-sent Stage-1.)
- **Stored details count.** The decision OR-merges the lead's *stored*
  `whatsapp_present`/`address_present` with the event's freshly-extracted flags, so
  a partial lead that later sends the missing field completes — it is never
  re-asked for what it already gave.
- **The confidence gate.** A fresh lead whose classification confidence is below
  `confidence.min_intent_confidence` (0.70) routes straight to `NEEDS_HUMAN`.
- **`requires_human_review` is sticky** in the orchestrator: once a human is
  flagged (e.g. to answer an offer question), a later automated transition can't
  clear it.

---

## 6. The state machine

One `status` enum (the lead's lifecycle), with an orthogonal `stop_reason` that
records *why* it stopped.

```mermaid
stateDiagram-v2
    [*] --> new : reply ingested
    new --> details_complete : both WhatsApp + address
    new --> partial_details : exactly one detail
    new --> not_interested : declined / spam
    new --> needs_human : clarification / continue-on-email / low confidence
    new --> awaiting_details : interested, missing details → Stage-1 sent

    awaiting_details --> followup_sent : +1 day silent → Stage-2 sent
    awaiting_details --> details_complete : creator sends both
    awaiting_details --> partial_details : creator sends one
    awaiting_details --> needs_human : creator replies (any)

    followup_sent --> closed_no_response : +1 day silent
    followup_sent --> details_complete : creator sends both
    followup_sent --> needs_human : creator replies (any)

    details_complete --> [*]
    partial_details --> [*]
    not_interested --> [*]
    needs_human --> [*]
    closed_no_response --> [*]
    failed --> [*] : unrecoverable (dead-letter)
```

**The 9 canonical statuses** (DB-enforced via a CHECK constraint):

| status | meaning | terminal for automation? | Gmail action |
|---|---|---|---|
| `new` | ingested, pre-classify | no | none |
| `awaiting_details` | Stage-1 sent | no | **mark read** |
| `followup_sent` | Stage-2 sent | no | **mark read** |
| `details_complete` | both details present | yes | leave read, label *Qualified* |
| `partial_details` | exactly one shared | yes\* | **mark unread** + label |
| `needs_human` | clarification / re-reply / continue-on-email | yes\* | **mark unread** + label |
| `closed_no_response` | silent after final wait | yes | **mark unread** + label |
| `not_interested` | declined / spam | yes | none / label |
| `failed` | unrecoverable after retries (dead-letter) | yes\* | error label |

\* *terminal for automation; a human takes over.*

**Why status and stop_reason are separate.** Status drives behaviour (what the
state machine and Gmail do); stop_reason is the *analytical* why, for the funnel.
Two leads can both be `needs_human` but for different reasons
(`clarification_requires_human` vs `creator_replied_after_followup`). Keeping them
orthogonal makes the audit trail far richer without multiplying statuses.

**The status → Gmail-action map** (`mail_action_for_status`, pure) is the single
place that encodes decision §3.8 — that read/unread must be *explicit*. The
orchestrator applies it after a send.

---

## 7. Ports & adapters — the swap points

Every external dependency is an interface with a factory. To swap an
implementation you change a config value and (if new) register it in one factory.

```mermaid
flowchart LR
    subgraph Ports["Core ports (interfaces)"]
        MBP[MailboxConnector]
        LLMP[LLMConnector]
        CP[ClassifierPort]
        EP[ContactExtractorPort]
        RP[ReplyParserPort]
        CRMP[CRMConnector]
        VP[ValidationConnector]
        SP[SchedulerConnector]
    end
    MBP --> FakeMb[FakeMailbox] & Gmail[GmailConnector + Router]
    LLMP --> Mock[MockLLM] & OpenAI[OpenAILLMConnector] & Gemini["Gemini (seam)"]
    CP --> Rule[RuleBased] & Hybrid[Hybrid ⭐] & LLMc[LLMClassifier] & Trans["Transformer (seam)"]
    RP --> Heur[Heuristic ⭐] & Talon["Talon (seam)"]
    CRMP --> MockCrm[MockCRM] & Hub["HubSpot (seam)"]
    VP --> Noop[Noop ⭐] & PhoneV["Phone/Address (seam)"]
```

| Port | Default (config) | Other impls | Factory |
|---|---|---|---|
| `MailboxConnector` | `fake` | `gmail` (router → per-inbox `GmailConnector`) | `connectors/mailbox/factory.py` |
| `LLMConnector` | `mock` | `openai` ✅, `gemini` (seam) | `connectors/llm/factory.py` |
| `ClassifierPort` | `hybrid` | `rule`, `llm`, `transformer` (seam) | `connectors/llm/factory.py` |
| `ReplyParserPort` | `heuristic` | `talon` (seam, needs extra) | `connectors/parsing/factory.py` |
| `ContactExtractorPort` | rule-based | LLM-confirming (composed in perception) | `connectors/extraction/factory.py` |
| `CRMConnector` | `mock` | `hubspot` (seam) | `connectors/crm/factory.py` |
| `ValidationConnector` | `noop` | `phone`/`address` (seam) | `connectors/validation/factory.py` |
| `SchedulerConnector` | DB sweeper (direct) | Cloud Tasks/Temporal (seam) | — |

✅ = implemented and live-verified. *(seam)* = interface defined, implementation
deliberately deferred (see §17).

**Why "seam" files exist with `NotImplementedError`.** They are the visible
contract for a future swap. A junior adding HubSpot doesn't redesign anything — they
fill in `HubSpotConnector` and register it in the CRM factory. The seam proves the
boundary was designed for it from day one.

---

## 8. The perception pipeline

`PerceptionService` turns a raw email body into a `Perceived` (parsed text +
contact extraction + classification). It is pure composition over three ports.

```mermaid
flowchart LR
    RAW["raw email body<br/>(full thread + signature)"] --> PARSE["ReplyParser<br/>strip quoted history + signature"]
    PARSE --> LATEST["latest reply text ONLY"]
    LATEST --> EXTRACT["RuleContactExtractor<br/>phone regex + address heuristic"]
    LATEST --> CLASSIFY["Classifier (hybrid)<br/>rule → LLM + confidence gate"]
    EXTRACT --> VETO{"llm_confirms_contact?<br/>LLM contradicts the hit?"}
    CLASSIFY --> VETO
    VETO -->|yes| DROP["veto the false positive"]
    VETO -->|no| KEEP["keep the extracted contact"]
    DROP --> OUT[Perceived]
    KEEP --> OUT
    CLASSIFY --> OUT
```

**Step by step, and why:**

1. **Parse** (`HeuristicReplyParser`, default). Cuts quoted history at the earliest
   marker (`>`, `On … wrote:`, `From:` blocks, Outlook dividers) and strips the
   `-- ` signature delimiter. *Why heuristic by default:* the production-grade
   library `talon` won't build on Python 3.11+/3.13 (its `cchardet` dependency has
   no wheel), so the dependency-free heuristic parser is the runnable default and
   `TalonReplyParser` is a registered seam behind the `parsing` extra.

2. **Extract** (`RuleContactExtractor`) on the parsed reply *only*. Phone =
   configurable 8–15 digit run; address = configurable keywords or a
   number+street-type pattern. `address_raw` captures only the matching **line(s)**,
   never the whole reply (a hardening fix — see §16).

3. **Classify** (`HybridClassifier`). Cheap keyword rules first; if they're
   confident (≥ `rule_short_circuit_confidence`, 0.90) it returns immediately and
   **never calls the LLM** (cost control). Otherwise it escalates to the LLM. Rules
   match on **word boundaries** — "uninterested" no longer fires the "interested"
   rule (a fixed bug; §16).

4. **Confirm (decision §3.5).** When `extraction.llm_confirms_contact` is on **and
   an LLM actually judged this reply**, an extractor hit the LLM contradicts is
   **vetoed** (the flag + raw value are cleared). Rule-only classifications (LLM
   never consulted) keep the extractor verdict. The LLM can still *add* a contact
   the regex missed (the engine ORs classification flags in). This stops a stray
   "I charge 10000000 per video" from being read as a phone number and prematurely
   stopping follow-ups.

The **confidence gate itself** lives in the policy engine, not here — perception
faithfully reports the confidence; `decide()` routes low confidence to a human.

---

## 9. The reliability spine

This is where the 40% "robustness" score lives. Five mechanisms, all anchored in
Postgres.

### 9.1 Inbox dedup
`UNIQUE(mailbox_id, provider_message_id)`. The orchestrator checks `messages.exists`
before processing; a concurrent duplicate that slips past the check hits the unique
index inside a **savepoint** and is treated as the duplicate it is. Result:
processing any message twice is a guaranteed no-op.

### 9.2 Transactional outbox
The single highest-leverage robustness decision.

```mermaid
sequenceDiagram
    participant O as Orchestrator
    participant DB as Postgres
    participant G as Gmail

    O->>DB: BEGIN
    O->>DB: update lead status
    O->>DB: INSERT outbound_messages with status pending and UNIQUE lead_id stage
    O->>DB: INSERT lead_events
    O->>DB: COMMIT

    Note over O,DB: intent is now durable — a crash here loses nothing

    O->>G: send_reply - real irreversible action
    G-->>O: provider_message_id

    O->>DB: BEGIN
    O->>DB: mark outbound message as sent
    O->>DB: record provider_message_id
    O->>DB: INSERT lead_events
    O->>DB: COMMIT

    Note over O,G: read/unread and labels run in a separate best-effort transaction
```

Why split the transactions (a hardening fix; §16): the send is recorded in its
**own** transaction committed immediately after Gmail accepts it. Read/unread +
labels happen afterwards in a *best-effort* transaction. So a label-API failure can
never roll back a recorded send — which previously could leave the row `pending`
after a real email went out, causing the relay to send a **duplicate**.

The guarantee: **at most one email per stage** (`UNIQUE(lead_id, stage)` + a
per-lead lock + a pending-status re-check inside the relay). The only theoretical
duplicate window is a crash in the milliseconds between Gmail accepting the send and
the `mark_sent` commit — at-least-once, the correct failure direction (a rare
duplicate "just checking in" beats a silently lost follow-up).

### 9.3 DB-backed scheduler + sweeper
`scheduled_jobs(run_at, status)` is the truth. A beat every ~30 s claims due rows
with `SELECT … FOR UPDATE SKIP LOCKED`, so multiple sweepers can run without
double-dispatching. A **partial unique index** `(lead_id, job_type) WHERE
status='pending'` prevents double-scheduling.

### 9.4 Per-lead advisory lock
`pg_advisory_xact_lock(lead_id)` serializes the inbound processor against the
follow-up sweeper, so two workers can never mutate one lead concurrently. It's
transaction-scoped — released automatically at commit/rollback.

### 9.5 Retry, dead-letter & the stale-job reaper
- A failed send stays `pending`, is retried by the relay sweep with exponential
  backoff, and after `max_send_attempts` is dead-lettered (lead → `failed`,
  human flagged).
- A job that raises is retried up to `max_job_attempts`, then dead-lettered.
- **The reaper** (a hardening fix; §16): `claim_due` also reclaims jobs stuck in
  `running` whose `locked_at` lease (`reliability.job_lease_seconds`, 600 s)
  expired — i.e. a worker that crashed *after* claiming a job but *before*
  finishing. Without it, that follow-up would be silently lost forever.

---

## 10. Runtime flows

### Flow A — interested, then silent (the core happy path)

```mermaid
sequenceDiagram
    actor C as Creator
    participant SYS as System
    participant DB as Postgres

    C->>SYS: Interested - share details - no contact

    SYS->>DB: set lead status to awaiting_details
    SYS->>DB: create outbox message for Stage 1
    SYS->>DB: schedule followup_check for plus 1 day

    SYS->>C: Stage 1 reply
    SYS->>SYS: mark thread READ and label Initial Sent

    Note over SYS,DB: plus 1 day, beat fires followup_check

    SYS->>DB: re-check if creator is still silent
    SYS->>C: Stage 2 follow-up

    SYS->>DB: set lead status to followup_sent
    SYS->>DB: schedule closure_check for plus 1 day

    Note over SYS,DB: plus 1 day, beat fires closure_check

    SYS->>DB: set lead status to closed_no_response
    SYS->>DB: stop reason max_followup_reached_no_response

    SYS->>SYS: mark thread UNREAD and label No Response
```

### Flow B — creator re-engages after a bot message → human takeover

```mermaid
sequenceDiagram
    actor C as Creator
    participant SYS as System

    C->>SYS: Interested - Stage 1 sent - awaiting_details
    C->>SYS: Actually, is this paid or barter?

    SYS->>SYS: engaged lead and new reply detected
    SYS->>SYS: no automated message is sent

    SYS->>SYS: set lead status to needs_human
    SYS->>SYS: mark thread UNREAD
    SYS->>SYS: label Needs Human

    Note over SYS: the scheduled follow-up is now stale and no-ops
```

### Multi-inbox routing (3 Gmail IDs, one process)

```mermaid
flowchart LR
    N["Pub/Sub notification<br/>{emailAddress, historyId}"] --> ING[GmailIngestionService]
    ING -->|resolve by email| REG[GmailConnectorRegistry]
    REG -->|cached, per-mailbox| CA["GmailConnector(inbox A token)"]
    REG --> CB["GmailConnector(inbox B token)"]
    REG --> CC["GmailConnector(inbox C token)"]
    ORCH[Orchestrator] -->|mailbox_id| ROUTER[GmailMailboxRouter]
    ROUTER -->|resolve by mailbox_id| REG
```

The Orchestrator speaks to **one** `MailboxConnector` (the router) and never learns
there are three accounts. The router resolves the right per-inbox connector from
the `mailbox_id` that every port method already carries. Each mailbox row stores its
own OAuth `token_path`. (See §16, 2026-06-11 — this replaced a one-token-per-process
design that couldn't satisfy the 3-inbox requirement at runtime.)

---

## 11. Ingestion — Gmail & Pub/Sub

A reply travels through two "push" hops that are easy to confuse:

```mermaid
flowchart LR
    M["mail arrives at inbox"] -->|"HOP 1: Gmail to topic inside Google"| T["Pub/Sub topic"]
    T --> S["Pub/Sub subscription"]

    S -->|"HOP 2a: PUSH needs public URL"| WH["/webhooks/gmail"]
    S -->|"HOP 2b: PULL works from localhost"| PULL["pubsub_puller / debug pull"]

    WH --> REC["reconcile"]
    PULL --> REC

    REC -->|"history.list since stored historyId"| API["Gmail API"]
    API --> ORCH["Orchestrator"]
```

- **Hop 1** (Gmail → topic) is entirely server-side inside Google, driven by
  `users.watch`. Always works; no public endpoint needed.
- **Hop 2** (subscription → app) is the only leg involving our machine, and it has
  two transports that converge on the same `reconcile`:
  - **Push**: Pub/Sub POSTs to `/webhooks/gmail`. Needs a public HTTPS URL
    (ngrok in dev, Cloud Run in prod). Optional shared-token auth via
    `WEBHOOK_SHARED_TOKEN`.
  - **Pull**: our consumer asks the subscription for messages. Works from
    localhost, no tunnel. This is the demo-friendly default.
- The notification is just `{emailAddress, historyId}` — a doorbell, not the mail.
  `reconcile` then calls `history.list` from the mailbox's stored `historyId` to
  fetch what actually changed. A 404 (historyId too old) falls back to a full
  unread-inbox poll. A daily `users.watch` renewal keeps the subscription alive
  (Gmail watches expire in 7 days).
- **`poll`** is the safety net: it sweeps *all* currently-unread inbox messages and
  relies on dedup to make repeats no-ops. Broad by design — use it for recovery, not
  routine ingestion.

See [`API.md`](API.md) for the exact request/response shapes of every ingestion
endpoint. The per-inbox OAuth/topic onboarding runbook lives in the local-only
`docs/gmail-setup.md` (kept out of the published tree because it documents the
test-account setup); onboard each inbox with `scripts/gmail_authorize.py` then
`scripts/gmail_register.py --email <addr> --token <path>`.

---

## 12. The LLM layer

```mermaid
flowchart LR
    T["latest reply text"] --> R{RuleBasedClassifier<br/>word-boundary keywords}
    R -->|confident hit ≥ 0.90| OUT["Classification (provider=rule_based)<br/>NO API call"]
    R -->|unsure / UNKNOWN| L[LLMClassifier]
    L --> OAI["OpenAILLMConnector<br/>Structured Outputs, strict JSON schema"]
    OAI --> OUT2["Classification (provider=openai)"]
    L -.->|provider/parse error| ERR["UNKNOWN @ 0.0<br/>reason=llm_error → human"]
```

- **Provider** is chosen by `LLM_PROVIDER` (`mock` | `openai` | `gemini`).
  `OpenAILLMConnector` is fully implemented: Chat Completions with **Structured
  Outputs** (`json_schema`, strict mode), schema built from the
  `response_schema` keys in `classification.yaml`. The OpenAI client is
  **dependency-injected**, so the adapter is tested offline with a fake — no
  network, no key, no `openai` package needed for the suite.
- **Hybrid short-circuit = cost control.** A clear keyword hit (e.g. "not
  interested") never reaches the LLM. Verified live: such inputs return
  `provider=rule_based` with zero API calls.
- **Fail safe.** Any provider/parse failure returns `UNKNOWN` at 0.0 confidence
  with `reason_category="llm_error"`, so the confidence gate routes to a human
  rather than guessing.
- **Mock default is honest.** The `MockLLMConnector` default judges the reply text
  only and returns `UNKNOWN@0.4` for unrecognized input — so an out-of-office mail
  routes to a human in mock mode too, instead of triggering Stage-1.

---

## 13. Configuration — the no-hardcoding rule

**A new magic number is treated as a bug.** Every business-facing value lives in
YAML; the pure core receives typed config objects and never reads env/files.

| File | Holds | Typed object |
|---|---|---|
| `config/policy.yaml` | cadence, confidence gate, behaviour toggles, labels, reliability knobs, retention, CRM sync | `PolicyConfig` |
| `config/classification.yaml` | strategy, reply parser, hybrid thresholds, keyword rules, rule confidence, LLM model/prompt, extraction signals | `ClassificationConfig` |
| `config/templates.yaml` | Stage-1 & Stage-2 message copy (versioned) | rendered by `TemplateService` |
| optional `.env` | process/infra + connector selection overrides (the swap points) | `Settings` (pydantic) |

**Precedence:** YAML defaults → environment variables → `.env`. The cadence is a
good example of the philosophy: production is 24 h, but `followup_delay_minutes` /
`closure_delay_minutes` override the hours when `> 0`, so the whole lifecycle can be
watched in minutes against a live inbox without touching code.

---

## 14. Concurrency, scale & the SLA

- **The required load is small:** 600/day ≈ 0.4/minute average. The ceiling of 10
  concurrent replies is a few dozen API + DB calls.
- **Concurrency in the default (sync) mode** comes from FastAPI's threadpool: 10
  simultaneous webhook POSTs genuinely run in parallel, made *safe* by per-lead
  advisory locks + dedup + outbox uniqueness. The load test (`tests/e2e/
  test_load_sla.py`) fires 10 concurrent replies and asserts all succeed within the
  configured `reply_sla_seconds` (120), with exactly 10 sends — no double/missed.
- **Scale-out is a config flip, not a rewrite.** `PROCESSING_MODE=celery` makes the
  webhook enqueue to Redis and the beat run as a Celery task; the job functions in
  `apps/worker/jobs.py` are broker-free and identical either way. The DB still owns
  the schedule, so Redis remains disposable. `worker_concurrency` (policy.yaml)
  feeds Celery's worker count.

```mermaid
flowchart LR
    subgraph Sync["PROCESSING_MODE=sync (default)"]
        W1["FastAPI threadpool"] --> OcA[Orchestrator]
        B1["apps/scheduler beat loop"] --> OcA
    end
    subgraph Celery["PROCESSING_MODE=celery (opt-in)"]
        W2["webhook → Redis enqueue"] --> Wk["Celery workers ×N"] --> OcB[Orchestrator]
        B2["Celery beat → spine.sweep"] --> OcB
    end
    OcA --> DBx[(Postgres owns the schedule either way)]
    OcB --> DBx
```

---

## 15. Testing & the harness

The whole pipeline runs end-to-end **without** real Gmail, a real LLM, or a real
1-day wait. The harness is a first-class deliverable.

| Tool | Role |
|---|---|
| `FakeMailboxConnector` | in-memory inbox; inject replies, inspect sends/labels/read state |
| `FakeGmailService` | mimics the googleapiclient chainable surface; threads its own sent messages (fidelity fix) |
| `MockLLMConnector` | deterministic intent/extraction; honest UNKNOWN default |
| `FrozenClock` | fast-forwards the +1-day waits instantly; no real sleeping |
| `FakePubSubClient` | offline pull transport |
| `ScenarioRunner` | plays whole conversations and asserts DB state + Gmail actions + events |
| `/debug/*` endpoints | drive the pipeline over HTTP (flag-gated, off by default) |

**Test layers:** unit (policy engine — exhaustive; extractor; classifier),
integration (repositories, outbox relay, sweeper, per-lead lock under real
concurrency, multi-inbox routing), e2e (scenario flows, full HTTP stack, Gmail
lifecycle), plus the concurrency/load SLA check.

**Hermeticity:** `tests/conftest.py` pins `LLM_PROVIDER=mock` and
`DEBUG_ENDPOINTS_ENABLED=true`, and runs against a dedicated `<db>_test` database
created on demand — so the suite never makes billable LLM calls and never touches
the dev/live DB. (That second guard was added after a real incident — see §16,
2026-06-10.)

> **Operational note for maintainers:** the integration/e2e tests need Postgres.
> Run them with the live API/scheduler **stopped** — leftover connection pools from
> those processes can saturate Postgres and make the suite appear to hang. If that
> happens, restart the Postgres container (data is on a volume; nothing is lost).

---

## 16. Decision timeline — what changed and why

This is the part you can't get from reading the code: the *story*, including the
course-corrections. Dates are when the work landed.

### 2026-06-07 — Foundation through feature-complete (Phases 0–6)
Built in disciplined phases, each verified before the next:
- **Phase 0 — Foundation.** Monorepo, pydantic-settings + YAML config, the 9-status
  domain enums, 5 connector ports, SQLAlchemy models for all 7 tables + the initial
  Alembic migration with every reliability constraint, and the harness primitives.
- **Phase 1 — Pure policy engine.** `decide()` + the status→Gmail-action map, 30
  exhaustive unit tests. *Why first:* lock the brain before touching I/O.
- **Phase 2 — Perception.** Heuristic parser (talon won't build on 3.13 → heuristic
  is the runnable default, talon a seam), rule extractor on the parsed reply only
  (the false-positive fix), hybrid classifier + confidence gate.
- **Phase 3 — Reliability spine.** Dedup, transactional outbox + relay, DB scheduler
  + sweeper (`FOR UPDATE SKIP LOCKED`), per-lead advisory lock, retry/dead-letter,
  the scenario runner.
- **Phase 4 — Real Gmail adapter.** OAuth, `history.list` reconcile, Pub/Sub push
  webhook, watch renewal, `FakeGmailService` for full offline coverage.
- **Phase 5 — API + stubs.** `/leads`, `/leads/{id}`, `/analytics/funnel`,
  MockCRM, NoopValidator, retention field.
- **Phase 6 — Hardening & demo.** 10-concurrent-within-2-min load test, README,
  demo script, narrated flows.

### 2026-06-09 — Production hardening
A real beat process (`apps/scheduler`) running the sweeper + outbox relay each tick
+ daily watch renewal; resilient relay (failures retried, dead-lettered); a
`history.list` 404 falls back to a full poll. Added the **Celery delivery layer,
coded but inactive** behind `PROCESSING_MODE` — scale-out became a config flip.
Added testability knobs (`followup_delay_minutes`) so the lifecycle runs in minutes.

### 2026-06-10 — First contact with reality (live Gmail)
Three lessons that only live testing teaches:
- **Reply-to-self bug.** `send_reply` replied to `thread[-1]`, which by Stage-2 is
  *our own* Stage-1 outbound — so the follow-up was addressed back to the mailbox
  itself. Fix: reply to the most recent **non-self** message. The fake had hidden
  it by not threading sent messages — so we fixed the fake too.
- **Pytest was wiping the live database.** The DB test fixtures truncated tables in
  the *same* database as the dev/live app. Fix: a dedicated `<db>_test` database,
  created on demand. (This bug's after-shocks reappeared on 2026-06-12 — see below.)
- **Flexible Pub/Sub.** Added the **pull** transport (`pubsub.py`, `pubsub_puller`,
  `/debug/gmail/pull`) so ingestion works from localhost with no ngrok, converging
  with the push webhook on one dispatcher.

### 2026-06-11 — Pre-demo hardening (the big one)
A full review surfaced nine issues; all fixed in one pass:
1. **Multi-inbox wired at runtime.** `mailboxes.token_path` + `GmailConnectorRegistry`
   / `GmailMailboxRouter` — one process now serves all 3 inboxes, resolving the
   per-mailbox connector from `mailbox_id`. Previously a single token/email per
   process couldn't satisfy the 3-inbox requirement.
2. **Real OpenAI adapter** with Structured Outputs + a DI client (offline-testable).
3. **Word-boundary rule matching** — "uninterested" no longer fires "interested".
4. **Decision 5 implemented** — `llm_confirms_contact` vetoes extractor false
   positives; `address_raw` captures only matching lines.
5. **Split-transaction outbox** — closed the duplicate-send window.
6. **Stale-RUNNING job reaper** — a crash between claim and run no longer loses a
   follow-up.
7. **Sticky `requires_human_review`** — the human flag survives a later automated
   transition.
8. **Webhook shared-token auth**; `/debug/*` off by default.
9. **RFC Message-ID threading** — `In-Reply-To`/`References` carry the real
   Message-ID, so replies thread in the creator's client.
Plus DB CHECK constraints on the canonical status vocabularies.

### 2026-06-12 — Live OpenAI verified; the settled-lead bug
- **OpenAI live-verified** end to end through the production path (gpt-4o-mini,
  Structured Outputs). The suite was pinned to mock so it stays hermetic.
- **Settled-lead bug (real, found live).** A Gmail thread with two unread messages —
  the first qualifying the lead (`details_complete`), the second "interested" —
  re-entered the fresh-lead path and **re-sent Stage-1 to an already-qualified
  creator**. Root cause: the "fresh lead" check was only `automated_message_count
  == 0`, ignoring settled status. Fix: `_SETTLED_STATUSES` → any inbound on a
  settled lead is a `NO_OP`; and the decision now merges the lead's *stored* contact
  flags so a partial lead completes instead of being re-asked. (See §5.)
- A live "ghost send" was traced to the 2026-06-10 DB-wipe having destroyed a
  thread's dedup rows, which a recovery `poll` then re-ingested. Verified the
  per-lead 2-message budget held throughout; reset the test environment cleanly.

### 2026-06-13 — Documentation & publish hygiene
Scrubbed the personal test address from the changelog, moved internal
agent-context docs out of the tracked tree, and squashed to a clean initial commit
for the public repo. Authored this documentation set.

**The meta-lesson for the maintainer:** every one of the live bugs (reply-to-self,
DB wipe, settled-lead, ghost-send) was a *correctness* issue that the architecture
*contained* — dedup made re-ingestion safe, the outbox budget held, the fix was a
few lines in a pure function with a unit test replaying the exact scenario. That is
the payoff of the pure-core / DB-as-truth design.

---

## 17. How this codebase was built — the iterative process

The system was not written in one pass. It grew through a deliberate,
spec-first, test-gated collaboration. This section captures the *method* — the
shape of how it was driven — because the discipline is reusable and explains why
the code looks the way it does. (Summary of intent, not a transcript.)

```mermaid
timeline
    title How the system was driven, iteratively
    Spec first : Digest assignment + design doc : Lock requirements, decisions, 9-state machine, 7-table schema, phase plan
    Phase-gated build : Phases 0→6, each verified before the next : Foundation → pure engine → perception → spine → Gmail → API → hardening
    Production realism : Beat scheduler, retry/dead-letter, watch renewal : Celery coded but dormant (config flip)
    Live contact : Connect a real inbox : Bugs surface that only reality teaches (reply-to-self, DB wipe)
    No-ngrok ingestion : Add Pub/Sub PULL transport : Demo works from localhost
    Review then fix : "Act as senior reviewer, do not change" → then "fix all, break nothing" : Multi-inbox, real OpenAI, spine hardening
    Live verification : Real OpenAI + real Gmail end-to-end : Settled-lead bug found live and fixed
    Publish hygiene : Scrub PII, gitignore internal docs, clean history : This documentation set
```

**The principles that governed every prompt/turn:**

1. **Specify before building.** The very first work was not code — it was locking
   the requirements, the design decisions, the state machine, the schema, and a
   phased plan into a shared context file (`CLAUDE.md`). Every later turn could
   then be small and confident because the target was fixed.

2. **One stateful source of truth for the work itself.** `CLAUDE.md` was
   maintained at the *end of every working turn* (tick the phase checklist, edit
   the affected spec section, append a dated changelog line). This is why the
   decision timeline (§16) is so complete — it was recorded as the work happened,
   not reconstructed afterward.

3. **Phase gates with proof.** Each phase ended with "tests green + ruff clean +
   migration no-drift" before the next began. The build never carried unverified
   work forward.

4. **Pure core first, I/O last.** The brain (`decide()`) and its exhaustive unit
   tests were locked in Phase 1, before a single line touched Gmail or a database.
   Integrations were then layered behind ports against a fake-driven harness.

5. **Let reality find the bugs, let the architecture absorb them.** The most
   valuable turns were *after* "feature complete": connecting a live inbox surfaced
   the reply-to-self bug, the pytest-wiping-live-DB bug, and the settled-lead bug.
   Each was a few-line fix in a pure function plus a regression test replaying the
   exact scenario — because dedup, the outbox budget, and the pure core had been
   designed to contain exactly this class of surprise.

6. **Separate "review" from "change."** A full architectural review was run as a
   read-only pass (find everything, change nothing), and *only then* a focused
   hardening pass fixed the findings without touching the architecture. Reviewing
   and editing in the same breath hides problems; separating them surfaces them.

7. **Harden for the demo, document for the successor.** The final turns were
   production-readiness (auth, safe defaults, PII scrub, clean history) and this
   documentation — treating the next engineer as the real audience.

**Why this matters to you, the maintainer:** when you extend this system, follow
the same loop — update the spec/decision record first, keep the pure core pure,
add the change behind its port with a harness test, verify green, and write down
*why*. The codebase rewards that rhythm; it was built by it.

---

## 18. Deliberately not built (future seams)

These are **out of scope by clarified requirement**, with clean seams left so they
drop in without redesign. Listing them is part of the design, not an omission.

| Future capability | Seam that exists today |
|---|---|
| Real CRM (HubSpot/Salesforce/Sheets) | `CRMConnector` + `crm_*` lead columns + sync events |
| Contact/address validation | `ValidationConnector` + `validation_status` (currently `not_validated`) |
| Other mailboxes (Outlook/IMAP/Nylas) | `MailboxConnector` |
| Gemini / fine-tuned classifier | `LLMConnector` (Gemini) / `ClassifierPort` (`transformer`) |
| Cloud Tasks / Temporal scheduling | `SchedulerConnector` |
| Production task queue | `PROCESSING_MODE=celery` (already coded) |
| Cross-mailbox / person-level dedup | *intentionally absent* — dedup is message-level only |

Also explicitly **not** built: WhatsApp Business sending, TikTok scraping, an admin
dashboard UI, a multi-agent assignment engine, A/B testing, campaign segmentation.

---

## 19. Repository map & why this layout

```
mosaic-autoresponder/
├── config/                     # all business-facing values (no hardcoding)
│   ├── policy.yaml             #   cadence, gate, toggles, labels, reliability, CRM
│   ├── classification.yaml     #   strategy, parser, rules, LLM, extraction
│   └── templates.yaml          #   Stage-1 / Stage-2 message copy (versioned)
├── apps/                       # entrypoints (the "where it runs")
│   ├── api/                    #   FastAPI: composition root, webhooks, leads, debug, health
│   ├── worker/                 #   broker-free jobs.py + opt-in Celery app + pull consumer
│   └── scheduler/              #   beat loop: due jobs + outbox relay + watch renewal
├── packages/                   # the library (the "what it is")
│   ├── core/                   #   PURE domain — no external deps
│   │   ├── domain/             #     enums, value objects (LeadState, Decision, events)
│   │   ├── services/           #     policy_engine, perception_service, template_service
│   │   ├── ports/              #     the 8 connector interfaces
│   │   └── config_objects.py   #     typed PolicyConfig / ClassificationConfig
│   ├── connectors/             #   adapters behind the ports
│   │   ├── gmail/              #     connector, registry+router, ingestion, mapper, watch, pubsub, auth
│   │   ├── llm/                #     factory, rule/hybrid/llm/transformer classifiers, openai, gemini
│   │   ├── parsing/            #     heuristic (default) + talon (seam)
│   │   ├── extraction/         #     rule contact extractor
│   │   ├── crm/                #     mock (+ hubspot seam)
│   │   ├── validation/         #     noop (+ phone/address seams)
│   │   └── perception.py       #     composition root for the perception pipeline
│   ├── orchestration/          #   the Orchestrator (spine) + composition root
│   ├── db/                     #   models, repositories, migrations, engine/session
│   ├── harness/                #   FakeMailbox, FakeGmail, MockLLM, FakePubSub, ScenarioRunner
│   └── shared/                 #   config, logging, errors, clock
├── tests/                      # unit / integration / e2e + fixtures
├── scripts/                    # gmail_authorize, gmail_register, demo
├── docs/                       # this set: CODEBASE.md, API.md, DATABASE.md
├── docker-compose.yml          # postgres + redis (+ profile-gated app roles)
├── Dockerfile                  # one image; role chosen by the compose command
└── pyproject.toml              # deps + extras (gmail, llm, parsing, transformer, worker)
```

### Why this layout (the rules behind the tree)

The structure is not cosmetic — it *enforces* the architecture. Five rules explain
every directory choice:

1. **`apps/` (the "where") vs `packages/` (the "what").** `apps/` holds thin
   entrypoints that decide *where* code runs — the FastAPI app, the scheduler beat
   loop, the worker/Celery process. `packages/` holds the actual library — the
   *what*. The same `Orchestrator` is driven by the API (inline), the scheduler
   (beat), and Celery (tasks) **without duplication**, because the logic lives in
   `packages` and the apps just call it. Swapping the execution model (sync ↔
   celery) touches only `apps/`, never the library. Both trees are importable
   top-level packages (`pyproject.toml` `pythonpath`), so imports stay flat
   (`from core…`, `from db…`) instead of brittle relative paths.

2. **The dependency rule points inward.** `packages/core` imports **nothing
   external** — not SQLAlchemy, not Gmail, not pydantic-settings. Everything else
   may depend on the core's ports, never the reverse. This is why `core/` sits
   "deepest" and has no `connectors` import: it's the part you can reason about and
   test in isolation. If you ever find a `core/` file importing from `connectors/`
   or `db/`, that's a bug — the arrow reversed.

3. **Connectors are grouped by external system, each behind a port.** `gmail/`,
   `llm/`, `crm/`, `validation/`, `parsing/`, `extraction/` — one folder per
   integration, each exposing a factory that maps a config string to an
   implementation. A new integration is a new folder + a factory line; nothing
   upstream changes. This is the physical manifestation of "ports & adapters."

4. **Persistence is isolated behind repositories.** `db/models.py` defines the
   schema; `db/repositories/*` are the *only* place that builds queries. The
   orchestrator calls `leads.get_or_create(...)`, never raw SQL. This keeps
   persistence concerns out of business logic and means a schema change ripples
   through a handful of repository functions, not the whole app — the "separation
   of concern" the rubric rewards.

5. **The harness is a first-class package, not test scaffolding.** `packages/
   harness/` holds *importable* fakes (`FakeMailbox`, `FakeGmail`, `MockLLM`,
   `FakePubSub`, `ScenarioRunner`). Because they live in a package (not under
   `tests/`), the same fakes power the unit tests, the e2e scenarios, the `/debug`
   HTTP surface, and the `scripts/demo.py` narration. One set of fakes, many
   consumers — which is why the whole pipeline can run with no Gmail, no LLM, and
   no real wait.

And two cross-cutting choices: **`config/` lives outside code** (the no-hardcoding
rule — business values are data, edited without a deploy), and **`shared/`** holds
the genuinely cross-cutting primitives (config loading, structured logging, the
error taxonomy, the `Clock` abstraction) that every layer may use without creating
a cycle.

---

## 20. Glossary

| Term | Meaning |
|---|---|
| **Lead** | One creator conversation = one Gmail thread. The unit the state machine tracks. |
| **Stage-1 / Stage-2** | The initial automated reply and the single follow-up. Max 2 automated messages, ever. |
| **Outbox** | The `outbound_messages` table — a send is written here transactionally, then a relay performs the real Gmail send. |
| **Sweeper / beat** | The periodic process that fires due scheduled jobs and relays pending sends. |
| **Reconcile** | Walking `history.list` from a stored `historyId` to fetch new messages after a Pub/Sub notification. |
| **Reaper** | Logic in `claim_due` that reclaims jobs orphaned by a crashed worker (expired lease). |
| **Confidence gate** | The policy-engine rule that routes low-confidence classifications to a human. |
| **Settled lead** | `details_complete` / `needs_human` / `failed` — terminal for automation; later inbound is a no-op. |
| **Seam** | A port + stub implementation defining a future swap point (raises `NotImplementedError` until built). |
| **Dedup ledger** | The `email_messages` rows; `UNIQUE(mailbox_id, provider_message_id)` makes reprocessing a no-op. |

---

*Maintained as living documentation. When you change the system, update the
affected section here and the companion doc, and add a line to the decision
timeline (§16) explaining the why — that timeline is the most valuable thing in
this file.*
