# Robomate LeadGen

Autonomous end-to-end B2B lead generation, qualification, and outreach automation service built for **Robomate** (AI Solutions, Business Process Automation & Dedicated Engineering Teams).

The service runs on a schedule (and on demand via API/UI), ingests B2B demand signals from **Hacker News (Algolia API)** and **RemoteOK**, deduplicates and pre-filters noise deterministically in PostgreSQL before touching LLM tokens, qualifies candidates with strict Pydantic v2 **Structured Outputs**, dispatches hot-lead alerts (`score >= 7`) to **Telegram** and **Airtable** (with dual-tier rate limiting), and serves a lightweight **mini-CRM dashboard**.

---

## System Architecture

```mermaid
flowchart TD
    subgraph Sources ["1. Ingestion - BaseCollector"]
        direction LR
        HN["HackerNewsCollector<br/>Algolia Stories & Hiring/Freelancer"]
        RO["RemoteOKCollector<br/>Keyless JSON API + User-Agent"]
    end

    subgraph Pipeline ["2. Autonomous Pipeline - APScheduler 30m or Manual"]
        direction TB
        PS["PipelineService - asyncio.Lock Guard"]
        DEDUP["DB Deduplication - unique source + external_id"]
        PF["PreFilter Engine - Freshness, For Hire, Onsite, Role Rules"]
        CAP["Budget Guardrail - MAX_POSTS_PER_RUN=25"]
        LLM["BaseLLMQualifier - OpenAI Structured Outputs or MockLLM"]

        PS --> DEDUP
        DEDUP --> PF
        PF -->|Candidates| CAP
        CAP --> LLM
    end

    subgraph Storage ["3. Persistence - PostgreSQL 16 and Alembic"]
        DB[("PostgreSQL - leads, scrape_runs, notification_logs")]
    end

    subgraph Delivery ["4. Hot Lead Alerts - score >= 7"]
        direction LR
        TG["TelegramNotifier<br/>Bot API HTML + tenacity"]
        AT["AirtableNotifier<br/>5 RPS/Base & 50 RPS/PAT Limiter"]
    end

    subgraph Interface ["5. Mini-CRM and API - FastAPI"]
        direction LR
        API["FastAPI REST API<br/>leads, stats, runs, pipeline"]
        SPA["Vanilla JS + Tailwind SPA<br/>Filter, Copy Pitch, CRM Status"]
    end

    HN --> PS
    RO --> PS
    DEDUP --> DB
    PF -->|Noise| DB
    LLM --> DB
    DB --> TG
    DB --> AT
    DB <--> API
    API <--> SPA
```

---

## Token-Saving Pipeline Flow

```mermaid
sequenceDiagram
    autonumber
    participant Sched as APScheduler or UI
    participant Pipe as PipelineService
    participant DB as PostgreSQL
    participant PF as PreFilter
    participant LLM as OpenAI or Mock Qualifier
    participant Alerts as Telegram and Airtable

    Sched->>Pipe: run manual or scheduled
    Pipe->>DB: Create ScrapeRun running
    Pipe->>Pipe: Fetch HackerNews and RemoteOK 168h / 336h
    Pipe->>DB: Batch check source and external_id
    DB-->>Pipe: Return only unseen posts
    loop Each unseen post
        Pipe->>PF: evaluate post
        alt Rejected For Hire, Stale, Onsite, Off-topic
            Pipe->>DB: Save Lead filtered_out - 0 LLM tokens
        else Passed
            Pipe->>Pipe: Queue candidate
        end
    end
    Note over Pipe: Sort newest-first and slice MAX_POSTS_PER_RUN
    loop Each budgeted candidate
        Pipe->>LLM: qualify post with temperature 0
        Note over LLM: Returns pitch_draft=null if score < 6
        Pipe->>DB: Save Lead qualified with score, pain, budget, pitch_draft
    end
    loop Each hot lead score >= 7
        Pipe->>DB: Check notification_logs for idempotency
        Pipe->>Alerts: Send formatted alert with 5 RPS/base and 50 RPS/PAT limits
        Pipe->>DB: Upsert NotificationLog sent or failed
    end
    Pipe->>DB: Finalize ScrapeRun completed with metrics
```

---

## Tech Stack

- **Language & Tooling:** Python 3.12, `uv`, `Ruff` (lint & format), `pytest` + `pytest-asyncio`
- **Backend:** FastAPI, Uvicorn, Pydantic v2 (`pydantic-settings`), APScheduler (`AsyncIOScheduler`)
- **Database:** PostgreSQL 16, SQLAlchemy 2.0 (async) + `asyncpg`, Alembic (async migrations)
- **HTTP & LLM:** `httpx`, `tenacity`, OpenAI Python SDK (Structured Outputs) + deterministic `MockLLMQualifier`
- **Frontend:** Vanilla JS + Tailwind CSS (CDN), served directly by FastAPI (`/`)
- **Deployment:** Docker + `docker-compose.yml`

---

## Project Structure

```text
.
├── alembic/
│   ├── env.py                        # Async Alembic runner
│   └── versions/
│       └── 0001_initial_schema.py    # scrape_runs, leads, notification_logs
├── config/
│   └── company_profile.yaml          # Editable Robomate ICP, scoring rubric & pitch rules
├── src/
│   └── app/
│       ├── main.py                   # Composition root, lifespan, domain error handlers, SPA
│       ├── core/
│       │   ├── config.py             # Pydantic BaseSettings (.env, SecretStr) & YAML profile loader
│       │   ├── exceptions.py         # Domain exceptions (LeadNotFoundError, StorageError, etc.)
│       │   ├── http.py               # Shared HTTP retries, URL validation & secret redaction
│       │   ├── logging.py            # UTC structured logging
│       │   ├── rate_limit.py         # Dual-tier Airtable rate limiter (5 RPS/base, 50 RPS/PAT)
│       │   └── security.py           # Router-level X-API-Key auth (mandatory in production)
│       ├── db/
│       │   ├── base.py               # DeclarativeBase + naming conventions
│       │   ├── models.py             # Lead, ScrapeRun, NotificationLog + status StrEnums
│       │   └── session.py            # AsyncEngine & session factory
│       ├── schemas/
│       │   ├── lead.py               # LeadQualification (Structured Output) & CRM/Notifier DTOs
│       │   └── run.py                # ScrapeRunRead, DashboardStats, HealthResponse
│       ├── collectors/
│       │   ├── base.py               # BaseCollector ABC, RawPost, HTML cleaner, registry
│       │   ├── hackernews.py         # Algolia API stories + Who is Hiring / Freelancer threads
│       │   └── remoteok.py           # RemoteOK keyless JSON feed (skips data[0] disclaimer)
│       ├── filters/
│       │   └── pre_filter.py         # Deterministic noise, [For Hire], onsite & role filter
│       ├── llm/
│       │   ├── base.py               # BaseLLMQualifier ABC & YAML prompt builders
│       │   ├── openai_client.py      # OpenAI Structured Outputs (temperature=0, retries)
│       │   └── mock_client.py        # Zero-token deterministic qualifier for tests/demos
│       ├── notifiers/
│       │   ├── base.py               # BaseNotifier ABC, Retry-After parser & active registry
│       │   ├── telegram.py           # Telegram Bot API HTML alert notifier
│       │   └── airtable.py           # Airtable REST notifier (rate-limited + batch support)
│       ├── services/
│       │   ├── pipeline.py           # E2E orchestration (collect -> dedup -> filter -> LLM -> alert)
│       │   ├── lead_service.py       # Encapsulated DB queries, CRM mutations & KPI stats
│       │   └── scheduler.py          # APScheduler 30m background interval manager
│       ├── api/
│       │   ├── deps.py               # Service DI helpers (no SQLAlchemy leakage in routes)
│       │   └── routes/               # /api/health, /api/leads, /api/stats, /api/pipeline/run, /api/notifications/test, /api/runs
│       └── static/
│           ├── index.html            # Tailwind CDN mini-CRM dashboard
│           └── app.js                # Vanilla JS client
├── tests/                            # Unit & E2E integration tests (pytest)
├── .env.example
├── alembic.ini
├── docker-compose.yml
├── Dockerfile
└── pyproject.toml
```

---

## Quickstart

### Option 1: Docker Compose (Recommended)

1. Create your `.env` from the example template:
   ```bash
   cp .env.example .env
   ```
   - For zero-token local evaluation, set `LLM_PROVIDER=mock`.
   - For live AI qualification, keep `LLM_PROVIDER=openai` and set `OPENAI_API_KEY=...`.
   - Optionally configure `TELEGRAM_BOT_TOKEN` + `TELEGRAM_CHAT_ID` and/or `AIRTABLE_API_KEY` + `AIRTABLE_BASE_ID`.

2. Start PostgreSQL 16 and the FastAPI app (Alembic migrations run automatically on startup):
   ```bash
   docker compose up --build
   ```

3. Open:
   - **Mini-CRM Dashboard:** http://localhost:8000
   - **Interactive OpenAPI Docs:** http://localhost:8000/docs
   - **Health Check:** http://localhost:8000/api/health

---

### Option 2: Local Development with `uv`

1. Install Python 3.12 dependencies:
   ```bash
   uv sync --python 3.12
   ```
2. Configure `.env` (pointing `DATABASE_URL` to a running PostgreSQL instance, or `sqlite+aiosqlite:///./local_dev.db` for quick local testing):
   ```bash
   cp .env.example .env
   ```
3. Run database migrations:
   ```bash
   uv run alembic upgrade head
   ```
4. Start the server:
   ```bash
   uv run uvicorn app.main:app --reload
   ```

---

## Key Configuration & Business Rules

| Variable | Default | Purpose |
| --- | --- | --- |
| `ENABLED_COLLECTORS` | `hackernews,remoteok` | Active collector names from the collector registry |
| `FRESHNESS_HOURS` | `168` | Default lookback window (7 days) |
| `HN_FREELANCER_FRESHNESS_HOURS` | `336` | Extended 14-day window for monthly *Ask HN: Freelancer? Seeking freelancer?* threads |
| `MAX_POSTS_PER_RUN` | `25` | Caps posts sent to the LLM **after** DB deduplication and `PreFilter` |
| `LLM_CONCURRENCY` | `5` | Maximum parallel LLM qualification requests per pipeline run (via `asyncio.Semaphore`) |
| `HOT_LEAD_SCORE_THRESHOLD` | `7` | Minimum score (`1–10`) triggering Telegram/Airtable notifications |
| `LLM_PROVIDER` | `openai` | `openai` (Structured Outputs, `temperature=0.0`) or `mock` (offline deterministic) |
| `OPENAI_BASE_URL` | *(empty)* | Optional OpenAI-compatible endpoint (OpenRouter, Groq, Ollama, etc.) |
| `SCRAPE_INTERVAL_MINUTES` | `30` | APScheduler background interval |
| `API_KEY` | *(empty)* | `X-API-Key` secret protecting all `/api/*` endpoints except `GET /api/health` (mandatory when `APP_ENV=production`; empty allows open local demo only in `development`) |
| `AIRTABLE_BASE_RPS` / `AIRTABLE_PAT_RPS` | `5.0` / `50.0` | Rolling-window dual-tier rate limits per Base and per Personal Access Token |

### Airtable Dual-Tier Rate Limiting
`AirtableRateLimiter` (`src/app/core/rate_limit.py`) enforces both Airtable REST API ceilings concurrently using non-blocking rolling windows (`asyncio.Lock` is never held across `sleep`):
- **5 requests/sec per Base** (`(pat_hash, base_id)`), preventing base-level `429` throttling.
- **50 requests/sec per Personal Access Token** (`pat_hash`), preventing cross-base exhaustion when one PAT writes to multiple bases.
- Combined with `tenacity` retries honoring `Retry-After` headers on HTTP `429`.

---

## Extending in 5 Minutes (Interview Ready)

- **Add a new lead source:** Subclass `BaseCollector` in `src/app/collectors/`, implement `fetch_posts()`, call `register_collector("my_source", MyCollector.from_settings)`, import it in `src/app/collectors/__init__.py`, and add `my_source` to `ENABLED_COLLECTORS`.
- **Tune scoring or Robomate positioning:** Edit `config/company_profile.yaml` (`core_services`, `ideal_client_profile`, `scoring_rubric`, `pitch_guidelines`) — no Python edits required.
- **Add a new notification channel:** Subclass `BaseNotifier` in `src/app/notifiers/`, implement `send()`, and register it via `register_notifier("slack", SlackNotifier.from_settings)`.

---

## REST API Endpoints

| Method | Path | Auth | Description |
| --- | --- | --- | --- |
| `GET` | `/` | Public | Mini-CRM Single Page Application |
| `GET` | `/api/health` | Public | DB readiness, scheduler status, active collectors & notifiers |
| `GET` | `/api/leads` | `X-API-Key`\* | Paginated leads (`qualified_only`, `min_score`, `crm_status`, `source`, `search`) |
| `GET` | `/api/leads/{id}` | `X-API-Key`\* | Lead detail + `notification_logs` |
| `PATCH` | `/api/leads/{id}/status` | `X-API-Key`\* | Update CRM status (`new`, `contacted`, `rejected`) |
| `GET` | `/api/stats` | `X-API-Key`\* | KPI aggregates & latest `ScrapeRun` |
| `POST` | `/api/pipeline/run` | `X-API-Key`\* | Trigger manual pipeline run (`409 Conflict` if already running) |
| `POST` | `/api/notifications/test` | `X-API-Key`\* | Send a synthetic or real lead alert to configured notification channels |
| `GET` | `/api/runs` | `X-API-Key`\* | Recent pipeline execution audit history |

\*`X-API-Key` is required on all endpoints above whenever `API_KEY` is configured and is mandatory in `APP_ENV=production` (an empty `API_KEY` allows open access only in `development`).

---

## Quality & Testing

```bash
# Lint & format verification
uv run ruff check .
uv run ruff format --check .

# Run full unit & API integration test suite (no external API keys required)
uv run pytest -v
```
