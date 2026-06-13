# MosaicAutoResponder — API Reference & Guide

> **Audience:** anyone calling, operating, or extending the HTTP surface. Every
> endpoint is explained end to end — *what* it does, *why* it exists, its inputs,
> its outputs (with real example JSON), and the gotchas. For the system's internals
> see [`CODEBASE.md`](CODEBASE.md); for the data it returns see
> [`DATABASE.md`](DATABASE.md).

---

## Table of contents

1. [Overview & how the API fits](#1-overview--how-the-api-fits)
2. [Conventions](#2-conventions-base-url-auth-errors)
3. [Operational & admin endpoints](#3-operational--admin-endpoints)
   - [`GET /health`](#get-health)
   - [`GET /ready`](#get-ready)
   - [`GET /leads`](#get-leads)
   - [`GET /leads/{lead_id}`](#get-leadslead_id)
   - [`GET /analytics/funnel`](#get-analyticsfunnel)
4. [Ingestion endpoint](#4-ingestion-endpoint)
   - [`POST /webhooks/gmail`](#post-webhooksgmail)
5. [Debug & test endpoints](#5-debug--test-endpoints-flag-gated)
6. [End-to-end worked example](#6-end-to-end-worked-example)
7. [Interactive docs (Swagger)](#7-interactive-docs-swagger)

---

## 1. Overview & how the API fits

The HTTP surface has **three distinct purposes**, and it helps to keep them
separate in your head:

```mermaid
flowchart TB
    subgraph Ingestion["① INGESTION — how replies get in"]
        WH["POST /webhooks/gmail<br/>(Pub/Sub push)"]
    end
    subgraph Admin["② ADMIN / READ — observe the system"]
        L["GET /leads"]
        LD["GET /leads/{id}"]
        F["GET /analytics/funnel"]
        H["GET /health, /ready"]
    end
    subgraph Debug["③ DEBUG / TEST — drive it by hand (flag-gated)"]
        IR["POST /debug/inject-reply"]
        AC["POST /debug/advance-clock"]
        RD["POST /debug/run-due-jobs"]
        GP["POST /debug/gmail/poll · pull · reconcile · watch"]
    end
    WH --> ORCH[Orchestrator]
    Debug --> ORCH
    ORCH --> DB[(Postgres)]
    Admin --> DB
```

- **Ingestion** is how creator replies enter the system (the Pub/Sub push webhook).
- **Admin/read** lets you (or a future dashboard) observe leads, their full
  timelines, and the analytics funnel.
- **Debug/test** lets you drive the entire pipeline by hand — inject a reply,
  fast-forward the clock, fire due jobs — with no real Gmail, LLM, or 1-day wait.
  These are **gated** behind `DEBUG_ENDPOINTS_ENABLED` and are **off by default**.

The app is created in `apps/api/main.py`; routes live in `apps/api/routes/`.

---

## 2. Conventions (base URL, auth, errors)

| Aspect | Value |
|---|---|
| **Base URL (local)** | `http://localhost:8000` |
| **Content type** | `application/json` for all request/response bodies |
| **Auth (admin/read)** | none at the app layer — these are meant to sit behind your own gateway/VPN in production |
| **Auth (webhook)** | optional shared token: if `WEBHOOK_SHARED_TOKEN` is set, the push must include `?token=<value>` |
| **Auth (debug)** | gated by `DEBUG_ENDPOINTS_ENABLED` (default **false**); not mounted at all when off |
| **Errors** | FastAPI default shape — `{"detail": "..."}` with the appropriate 4xx/5xx status |
| **Timestamps** | ISO-8601 UTC strings |
| **IDs** | UUID strings |

---

## 3. Operational & admin endpoints

### `GET /health`

**Why:** the cheapest possible liveness probe — "is the process up?" Use it for
load-balancer/container health checks. Touches nothing.

**Request:** none.

**Response `200`:**
```json
{ "status": "ok" }
```

---

### `GET /ready`

**Why:** readiness — "can the app actually serve, i.e. is Postgres reachable?"
Distinct from `/health` because a process can be *up* but *not ready* (DB down).
Use it as a readiness gate before routing traffic.

**Request:** none.

**Response `200` (DB reachable):**
```json
{ "status": "ready", "db": "ok" }
```

**Response `200` (DB unreachable — note: still HTTP 200, body signals degradation):**
```json
{ "status": "degraded", "db": "error: OperationalError" }
```
> It deliberately returns 200 with a degraded body rather than 503, so the probe
> can distinguish "process dead" (no response) from "DB blip" (degraded body). Wire
> your orchestrator to treat `status != "ready"` as not-ready if you prefer hard
> gating.

---

### `GET /leads`

**Why:** list leads for an operator or dashboard — the primary "what's in the
pipeline?" view. Supports filtering by status and pagination.

**Query parameters:**

| Param | Type | Default | Notes |
|---|---|---|---|
| `status` | string | — | Filter to one canonical status (e.g. `awaiting_details`, `needs_human`). Omit for all. |
| `limit` | int | `50` | 1–500. |
| `offset` | int | `0` | For pagination. |

**Response `200`:**
```json
{
  "count": 2,
  "leads": [
    {
      "id": "44227047-d4a0-40d8-9686-34f685f87a92",
      "status": "awaiting_details",
      "stop_reason": null,
      "creator_email": "creator@example.com",
      "provider_thread_id": "19eb13b1182b3dca",
      "whatsapp_present": false,
      "address_present": false,
      "followup_count": 0,
      "automated_message_count": 1,
      "requires_human_review": false,
      "crm_sync_status": "not_required",
      "created_at": "2026-06-12T12:33:22.106829+00:00"
    }
  ]
}
```
`count` is the number of rows **returned** (after limit/offset), not the global
total — use `/analytics/funnel` for totals. Results are newest-first.

**Example:**
```bash
curl "http://localhost:8000/leads?status=needs_human&limit=20"
```

---

### `GET /leads/{lead_id}`

**Why:** the full story of one lead — everything a human needs to take over: its
current state, the captured contact details, the complete **event timeline**, every
**classification** the model produced, and every **outbound** message. This is the
endpoint that makes the system *explainable*.

**Path parameter:** `lead_id` (UUID).

**Response `200`** (summary fields as above, plus):
```json
{
  "id": "….",
  "status": "needs_human",
  "stop_reason": "creator_replied_after_followup",
  "whatsapp_raw": "+91 98765 43210",
  "address_raw": "12 MG Road, Bengaluru 560001",
  "crm_lead_id": null,
  "next_followup_at": null,
  "timeline": [
    { "event_type": "INBOUND_REPLY_RECEIVED", "new_status": null, "reason": null,
      "metadata": null, "created_at": "2026-06-12T12:33:25+00:00" },
    { "event_type": "INTENT_CLASSIFIED", "new_status": null, "reason": null,
      "metadata": { "intent": "INTERESTED_MISSING_DETAILS", "confidence": 0.95 },
      "created_at": "2026-06-12T12:33:25+00:00" },
    { "event_type": "INITIAL_REPLY_SENT", "new_status": null, "reason": null,
      "metadata": { "stage": "stage_1_initial" }, "created_at": "…" }
  ],
  "classifications": [
    { "intent": "INTERESTED_MISSING_DETAILS", "confidence": 0.95,
      "model_provider": "openai" }
  ],
  "outbound": [
    { "stage": "stage_1_initial", "send_status": "sent",
      "template_key": "INITIAL_MISSING_DETAILS" }
  ]
}
```

**Response `404`:**
```json
{ "detail": "lead not found" }
```

The `timeline` is the append-only `lead_events` audit trail in order — see
[`DATABASE.md`](DATABASE.md#lead_events) for the full event vocabulary.

---

### `GET /analytics/funnel`

**Why:** the aggregate health of the pipeline in one call — how many leads sit in
each status, and the distribution of stop reasons. This is the "capture different
stages for analysis" requirement, served straight from the database.

**Request:** none.

**Response `200`:**
```json
{
  "total": 42,
  "by_status": {
    "awaiting_details": 5,
    "followup_sent": 3,
    "details_complete": 12,
    "closed_no_response": 15,
    "needs_human": 4,
    "not_interested": 3
  },
  "by_stop_reason": {
    "none": 8,
    "both_details_received": 12,
    "max_followup_reached_no_response": 15,
    "creator_replied_after_followup": 4,
    "not_interested": 3
  }
}
```
`by_stop_reason` uses the key `"none"` for leads that have no stop reason yet
(still in flight).

---

## 4. Ingestion endpoint

### `POST /webhooks/gmail`

**Why:** the production ingestion path. Gmail's `users.watch` publishes a change
notification to a Pub/Sub topic; a **push** subscription delivers it here. The
handler is intentionally thin and idempotent — it decodes `{emailAddress,
historyId}` and triggers a reconcile (which fetches the actual new messages via
`history.list`). See [`CODEBASE.md` §11](CODEBASE.md#11-ingestion--gmail--pubsub)
for the full two-hop journey and the push-vs-pull choice.

**Query parameter:**

| Param | Type | Notes |
|---|---|---|
| `token` | string | Required **only if** `WEBHOOK_SHARED_TOKEN` is set. Put it in the push subscription's endpoint URL. Empty setting = no check (local/pull setups). |

**Request body** (the Pub/Sub push envelope):
```json
{
  "message": {
    "data": "eyJlbWFpbEFkZHJlc3MiOiJ5b3VAZ21haWwuY29tIiwiaGlzdG9yeUlkIjoxMjN9",
    "messageId": "12345"
  },
  "subscription": "projects/p/subscriptions/s"
}
```
`message.data` is base64-encoded JSON: `{"emailAddress": "...", "historyId": 123}`.

**Responses:**

| Status | When |
|---|---|
| `204 No Content` | accepted (also returned, as a no-op, when `message.data` is empty) |
| `403 Forbidden` | `WEBHOOK_SHARED_TOKEN` is set and `?token=` is missing/wrong |

**Behaviour note:** in `PROCESSING_MODE=sync` (default) the reconcile runs inline
before the 204. In `celery` mode it enqueues and acks immediately. Either way the
2-minute SLA has enormous headroom at this scale.

```mermaid
sequenceDiagram
    participant PS as Pub/Sub (push)
    participant WH as POST /webhooks/gmail
    participant ING as GmailIngestionService
    participant G as Gmail API
    PS->>WH: envelope {data: base64({email, historyId})}
    WH->>WH: verify ?token (if configured)
    WH->>ING: reconcile(email, historyId)
    ING->>G: history.list(since stored historyId)
    G-->>ING: new message ids
    ING->>ING: fetch + orchestrate each (dedup-safe)
    WH-->>PS: 204
```

---

## 5. Debug & test endpoints (flag-gated)

> **Mounted only when `DEBUG_ENDPOINTS_ENABLED=true`** (default false). These exist
> to drive the whole pipeline with no real Gmail, no real LLM, and no real 1-day
> wait — the backbone of local development and the demo. **Never enable in
> production.**

### `GET /debug/config`
**Why:** prove the system is config-driven — echoes the *effective* settings
(connectors selected, clock mode, cadence, behaviour toggles, parser/classifier).
Great first call to confirm an environment.
```json
{
  "connectors": { "mailbox_provider": "gmail", "classifier_strategy": "hybrid",
    "llm_provider": "openai", "crm_provider": "mock", "validation_provider": "noop" },
  "clock_mode": "system",
  "cadence": { "max_followups": 1, "max_automated_messages": 2,
    "followup_delay_hours": 24, "closure_delay_hours": 24,
    "followup_delay_minutes": 0, "closure_delay_minutes": 0, "reply_sla_seconds": 120 },
  "rules": { "partial_details_behavior": "stop_handoff",
    "offer_question_behavior": "stage1_and_flag", "explicit_unread_on_handoff": true },
  "reply_parser": "heuristic", "classifier_strategy_effective": "hybrid"
}
```

### `POST /debug/inject-reply`
**Why:** simulate a creator reply end to end **without** Gmail — the fastest way to
exercise the brain + spine. Creates/updates the lead, classifies, decides, enqueues
any send.

**Body:**
```json
{ "thread_id": "demo-1", "body": "Interested, please share details",
  "message_id": null, "mailbox_email": "brand@gmail.com",
  "sender_email": "creator@example.com" }
```
Only `thread_id` and `body` are required. **Response:**
```json
{ "lead_id": "…", "status": "awaiting_details",
  "decision": "SEND_INITIAL_REPLY", "duplicate": false }
```
`duplicate: true` (with null lead/status) means the `message_id` was already seen —
dedup working.

### `POST /debug/advance-clock`
**Why:** fast-forward the +1-day follow-up/closure instantly — only works when
`CLOCK_MODE=frozen`.

**Body:** `{ "minutes": 0, "hours": 0, "days": 1 }` → **Response:** `{ "now":
"2026-01-02T00:00:00+00:00" }`. Returns **`400`** if the clock isn't frozen (e.g.
on a live system using real time — there you simply wait, or use the minutes
cadence knobs).

### `POST /debug/run-due-jobs`
**Why:** fire the scheduler by hand instead of waiting for the beat — runs all due
`scheduled_jobs` once.
```json
{ "ran": 1, "jobs": [ { "lead_id": "…", "outcome": "SEND_FOLLOWUP", "error": null } ] }
```
Common `outcome` values: a `PolicyDecision` (e.g. `SEND_FOLLOWUP`,
`STOP_NO_RESPONSE`), `stale_noop` (a job that's no longer relevant), or `error`.

### `GET /debug/lead/{lead_id}/timeline`
**Why:** the raw event timeline for a lead (same data as `/leads/{id}` `timeline`,
standalone for quick inspection). Returns `{ "lead_id": "…", "events": [...] }`.

### Live-Gmail helpers (only meaningful when `MAILBOX_PROVIDER=gmail`)

| Endpoint | Why | Returns |
|---|---|---|
| `POST /debug/gmail/poll?email=` | Process the inbox's current **unread** messages now — test the live inbound→Stage-1 path with **no Pub/Sub subscription**. `?email=` picks which registered inbox (default `GMAIL_USER_EMAIL`). | `{ "processed": N }` |
| `POST /debug/gmail/reconcile` | Manually trigger a `history.list` reconcile (simulate a push). Body `{ "history_id": "...", "email": null }`. | `{ "processed": N }` |
| `POST /debug/gmail/watch` | Start/renew the `users.watch` for the configured mailbox + topic. | `{ "history_id": "...", "expiration_ms": ... }` |
| `POST /debug/gmail/pull?max_messages=10` | One-shot Pub/Sub **PULL**: drain pending notifications and process them — test the real push-notification path **without ngrok**. | `{ "pulled": N }` |

All four return **`400`** if `MAILBOX_PROVIDER != gmail` (or the relevant
topic/subscription isn't configured).

> **`poll` vs `pull` (important):** `pull` reacts to *new* Pub/Sub notifications
> only (a doorbell). `poll` sweeps **all currently-unread** inbox mail (a floor
> sweep) and relies on dedup to make repeats no-ops — use it for recovery, not
> routine ingestion, and only when the inbox has no stale unread mail. See
> [`CODEBASE.md` §11](CODEBASE.md#11-ingestion--gmail--pubsub).

---

## 6. End-to-end worked example

A complete lifecycle driven entirely over HTTP with the debug surface and a frozen
clock — exactly what `tests/e2e/test_http_full_stack.py` automates.

```bash
# 0) Confirm the environment (config-driven, frozen clock for fast-forward)
curl http://localhost:8000/debug/config

# 1) Creator shows interest, no contact details -> Stage-1 sent
curl -X POST http://localhost:8000/debug/inject-reply \
  -H 'content-type: application/json' \
  -d '{"thread_id":"demo-1","body":"Interested, please share details"}'
# -> { "lead_id": "<ID>", "status": "awaiting_details", "decision": "SEND_INITIAL_REPLY" }

# 2) It is visible in the pipeline, filtered by status
curl "http://localhost:8000/leads?status=awaiting_details"

# 3) +1 day with no reply -> the follow-up (Stage-2) fires
curl -X POST http://localhost:8000/debug/advance-clock \
  -H 'content-type: application/json' -d '{"days":1}'
curl -X POST http://localhost:8000/debug/run-due-jobs
# -> { "ran": 1, "jobs": [ { "outcome": "SEND_FOLLOWUP" } ] }

# 4) +1 day still silent -> closed_no_response
curl -X POST http://localhost:8000/debug/advance-clock \
  -H 'content-type: application/json' -d '{"days":1}'
curl -X POST http://localhost:8000/debug/run-due-jobs

# 5) Inspect the full story + the funnel
curl http://localhost:8000/leads/<ID>          # timeline + classifications + outbound
curl http://localhost:8000/analytics/funnel
```

For a **live Gmail** run, replace steps 1 & 3: send a real email to the mailbox,
then `POST /debug/gmail/pull` (or run the `pubsub_puller`), and let the scheduler
fire the follow-up (set `followup_delay_minutes` to test in minutes on a real
clock).

---

## 7. Interactive docs (Swagger)

FastAPI serves auto-generated interactive docs:

- **Swagger UI:** `http://localhost:8000/docs` — try every endpoint from the browser.
- **ReDoc:** `http://localhost:8000/redoc`
- **OpenAPI JSON:** `http://localhost:8000/openapi.json`

The debug endpoints appear in Swagger only when `DEBUG_ENDPOINTS_ENABLED=true`.

---

*When you add or change an endpoint, update this file and the worked example, and —
if it changes behaviour — the decision timeline in [`CODEBASE.md` §16](CODEBASE.md#16-decision-timeline--what-changed-and-why).*
