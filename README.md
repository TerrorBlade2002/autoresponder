# MosaicAutoResponder

Automated follow-up system for TikTok-affiliate creator outreach. When a creator
replies with interest but no WhatsApp/address, the system sends a fixed **Stage-1**
reply, waits **1 day**, sends a **single follow-up**, and stops — handing off to a
human on any reply, partial detail, or clarification, and logging every stage and
stop reason. Modular monolith, ports & adapters, **Postgres as the source of truth**.

> **New here?** Start with [`docs/CODEBASE.md`](docs/CODEBASE.md) — the complete
> engineering documentation (what, how, and *why*, with diagrams and a decision
> timeline). Then [`docs/API.md`](docs/API.md) and [`docs/DATABASE.md`](docs/DATABASE.md)
> for the endpoint and schema deep-dives.

---

## Documentation

| Doc | What it covers |
|---|---|
| [`docs/CODEBASE.md`](docs/CODEBASE.md) | **Start here.** Architecture, the pure policy engine, the state machine, ports & adapters, the reliability spine, runtime flows, ingestion, the LLM layer, concurrency/scale, testing, the full decision timeline (what changed and why), the iterative build process, and an annotated repo map. |
| [`docs/API.md`](docs/API.md) | Every HTTP endpoint end to end — admin/read, the Pub/Sub ingestion webhook, and the flag-gated debug surface — with example requests/responses and a full worked lifecycle. |
| [`docs/DATABASE.md`](docs/DATABASE.md) | The 7-table schema: every column and why, the reliability constraints, enumerated vocabularies, indexes, migrations, and a worked "lead's life in rows" example. |

---

## Design principles

- **Nothing business-facing is hardcoded.** Defaults, thresholds, cadence,
  templates, labels, and rule toggles live in `config/policy.yaml`,
  `config/classification.yaml`, and `config/templates.yaml` (env vars override).
  The pure core receives typed config objects.
- **Everything external is swappable behind a port** (`MailboxConnector`,
  `LLMConnector`, `ClassifierPort`, `ReplyParserPort`, `ContactExtractorPort`,
  `CRMConnector`, `ValidationConnector`, `SchedulerConnector`). Swap Gmail↔Fake,
  OpenAI↔Gemini↔Mock, rule↔LLM↔hybrid↔DistilBERT — by config, not code.
- **Reliability spine in Postgres** (where robustness lives): inbox dedup, an
  outbox for sends, a DB-backed scheduler, and a per-lead advisory lock.
  Correctness never depends on the broker.
- **Fake-driven test/debug harness** runs the whole pipeline with no real Gmail,
  no real LLM, and no real 1-day wait (a controllable clock).

## Architecture

```
3 Gmail IDs ─▶ Gmail connector (watch→Pub/Sub→webhook + history.list + poll)
                     │
                     ▼
            Ingestion + inbox dedup  (UNIQUE(mailbox,msg_id))
                     │
                     ▼
   CORE ENGINE  parse(reply) → extract(regex+LLM) → classify(rule→LLM, gated)
                     │                → decide(state,event)  [pure policy]
                     ▼
            POSTGRES (source of truth)  leads · email_messages · lead_events ·
            classifications · outbound(OUTBOX) · scheduled_jobs · mailboxes
              │                 │                  │
              ▼                 ▼                  ▼
        Gmail relay        Scheduler sweep    CRM sync (mock→HubSpot)
        + read/unread      (FOR UPDATE         + Noop validator
        + labels            SKIP LOCKED)
```

## Layout

```
apps/        api (FastAPI: health, /webhooks/gmail, /leads + /analytics, /debug), worker, scheduler
packages/    core (domain, services, ports), connectors (gmail, llm, parsing,
             extraction, crm, validation), orchestration (spine), db (models +
             Alembic + repositories), shared (config/logging/errors/clock), harness
config/      policy.yaml · classification.yaml · templates.yaml   <- all tunables
scripts/     demo.py    <- narrated end-to-end walkthrough on fakes
tests/       unit/ integration/ e2e/
```

## Quickstart

```bash
python -m venv .venv && .venv\Scripts\activate        # Windows (use source .venv/bin/activate on *nix)
pip install -e ".[dev]"
# Optional: create .env only when overriding the safe local defaults

docker compose up -d postgres redis                   # backing stores
alembic upgrade head                                  # apply the 7-table schema

pytest                                                # full suite (needs Postgres up)
python scripts/demo.py                                # narrated Flows A–D on fakes
uvicorn apps.api.main:app --reload                    # serve the API
```

## Demo (no Gmail / LLM / waiting required)

`python scripts/demo.py` walks the four canonical flows in-process on the fakes and
a frozen clock, printing lead status, Gmail actions, the event timeline, and the
funnel. The same flows are drivable over HTTP via the `/debug` surface:

```bash
curl -s localhost:8000/debug/config                                   # effective config (proves no hardcode)
curl -s -XPOST localhost:8000/debug/inject-reply \
     -H 'content-type: application/json' \
     -d '{"thread_id":"t1","body":"Interested, please share details"}'
curl -s -XPOST localhost:8000/debug/advance-clock -d '{"days":1}' -H 'content-type: application/json'
curl -s -XPOST localhost:8000/debug/run-due-jobs                      # fires the due follow-up
curl -s localhost:8000/leads?status=followup_sent
curl -s localhost:8000/analytics/funnel
```

## Read / admin API

| Endpoint | Purpose |
|----------|---------|
| `GET /leads?status=&limit=&offset=` | list leads (optionally filtered by status) |
| `GET /leads/{id}` | lead detail + timeline + classifications + outbound |
| `GET /analytics/funnel` | counts by status and by stop_reason |
| `POST /webhooks/gmail` | Gmail Pub/Sub push → reconcile via history.list |
| `GET /health`, `GET /ready` | liveness / readiness (DB check) |

## Configuration (no hardcoding)

- `config/policy.yaml` — cadence (`max_followups`, delays, SLA), the confidence
  gate, business-rule toggles (`partial_details_behavior`, `offer_question_behavior`),
  Gmail labels, reliability knobs, retention, CRM sync statuses.
- `config/classification.yaml` — classifier `strategy` (rule/llm/hybrid/transformer),
  `reply_parser` (heuristic/talon), keyword rules, LLM model/prompt version,
  extraction thresholds + address signals.
- `config/templates.yaml` — versioned Stage-1 / Stage-2 message copy.
- `.env` — connector selection + infra + clock mode + creds (env overrides YAML).

## Testing

`pytest` runs unit (pure policy engine — exhaustive; parser; extractor; classifier),
integration (perception pipeline, repositories, reliability spine, Gmail connector,
leads API, CRM/validation), and e2e (Flows A–D, Gmail-driven lifecycle, full-stack
HTTP, and the **10-concurrent-within-2-min load/SLA** check). DB-backed tests skip
automatically if Postgres is down.

## Capacity / SLA

600+/day ≈ 0.4/s average; the binding constraint is **10 concurrent within 2 min**.
A worker pool of ~10–20 clears it with large headroom (`test_load_sla.py` verifies
10 concurrent + a 60-reply burst). Postgres + Redis + a handful of workers is
correctly sized — microservices would be pure overhead here.

## Real vs mocked (current scope)

- **Real:** Gmail adapter (OAuth/fetch/send/label/read-unread, watch→Pub/Sub→webhook
  + history.list + safety-net poll), the full reliability spine, the read/admin API.
- **Mocked behind ports (swap-in later):** LLM provider (Mock; OpenAI/Gemini seams),
  CRM (Mock; HubSpot seam), validation (Noop; phone/address seams), and a
  fine-tuned DistilBERT classifier seam.
- **Manual demo step:** live OAuth tokens for the 3 inboxes + a Pub/Sub topic
  (no creds in this environment).

## Future extension points

Cross-mailbox dedup, full CRM, WhatsApp Business API sending, advanced address
validation, a fine-tuned classifier, an admin dashboard UI — all reachable by
implementing an existing port, without touching the policy engine.
