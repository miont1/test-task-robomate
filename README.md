# Robomate LeadGen

Autonomous end-to-end B2B lead generation, qualification, and outreach automation service built for **Robomate** (AI Solutions, Business Process Automation & Dedicated Engineering Teams).

The service runs on a schedule (and on demand via API/UI), ingests B2B demand signals from **Hacker News (Algolia API)** and **RemoteOK**, deduplicates and pre-filters noise deterministically in PostgreSQL before touching LLM tokens, qualifies candidates with strict Pydantic v2 **Structured Outputs**, dispatches hot-lead alerts (`score >= 7`) to **Telegram** and **Airtable** (with dual-tier rate limiting), and serves a lightweight **mini-CRM dashboard**.

---

## System Architecture

```mermaid
flowchart LR
    subgraph Sources ["1. Ingestion (BaseCollector)"]
        HN["HackerNewsCollector<br/>(Algolia Stories + Hiring/Freelancer Threads)"]
        RO["RemoteOKCollector<br/>(Keyless JSON API + Custom User-Agent)"]
    end

    subgraph Pipeline ["2. Autonomous Pipeline (APScheduler 30m / Manual Trigger)"]
        PS["PipelineService<br/>(asyncio.Lock Overlap Guard)"]
        DEDUP["DB Deduplication<br/>UNIQUE(source, external_id)"]
        PF["PreFilter Engine<br/>(Freshness, [For Hire], Onsite, Role & Demand Rules)"]
        CAP["Budget Guardrail<br/>MAX_POSTS_PER_RUN=25"]
        LLM["BaseLLMQualifier<br/>OpenAI Structured Outputs (temp=0) / MockLLM"]
    end

    subgraph Storage ["3. Persistence (PostgreSQL 16 + Alembic)"]
        DB[("PostgreSQL<br/>leads · scrape_runs · notification_logs")]
    end

    subgraph Delivery ["4. Hot Lead Alerts (score >= 7)"]
        TG["TelegramNotifier<br/>(Bot API HTML + tenacity)"]
        AT["AirtableNotifier<br/>(5 RPS/Base + 50 RPS/PAT Limiter + 429 Retry)"]
    end

    subgraph Interface ["5. Mini-CRM & API (FastAPI)"]
        API["FastAPI REST API<br/>(/api/leads, /api/stats, /api/runs, /api/pipeline/run)"]
        SPA["Vanilla JS + Tailwind CDN SPA<br/>(Filter, Copy Pitch, CRM Status, Run History)"]
    end

    HN --> PS
    RO --> PS
    PS --> DEDUP --> DB
    DEDUP --> PF
    PF -- "Noise" --> DB
    PF -- "Candidates" --> CAP --> LLM --> DB
    DB --> TG
    DB --> AT
    DB <--> API <--> SPA
```

---

## Token-Saving Pipeline Flow

```mermaid
sequenceDiagram
    autonumber
    participant Sched as APScheduler / UI
    participant Pipe as PipelineService
    participant DB as PostgreSQL
    participant PF as PreFilter
    participant LLM as OpenAI / Mock Qualifier
    participant Alerts as Telegram / Airtable

    Sched->>Pipe: run(trigger=manual|scheduled)
    Pipe->>DB: Create ScrapeRun(status=running)
    Pipe->>Pipe: Fetch HackerNews & RemoteOK (168h / 336h HN Freelancer)
    Pipe->>DB: Batch check (source, external_id)
    DB-->>Pipe: Return only unseen posts
    loop Each unseen post
        Pipe->>PF: evaluate(post)
        alt Rejected (For Hire / Stale / Onsite / Off-topic)
            Pipe->>DB: Save Lead(filtered_out, filter_reason) [0 LLM tokens]
        else Passed
            Pipe->>Pipe: Queue candidate
        end
    end
    Note over Pipe: Sort newest-first & slice [:MAX_POSTS_PER_RUN]
    loop Each budgeted candidate
        Pipe->>LLM: qualify(post) [temperature=0, Pydantic v2]
        Note over LLM: Returns pitch_draft=null if score < 6
        Pipe->>DB: Save Lead(qualified, score, pain, budget, pitch_draft)
    end
    loop Each hot lead (score >= 7)
        Pipe->>DB: Check notification_logs (idempotency)
        Pipe->>Alerts: Send formatted alert (Airtable 5 RPS/base + 50 RPS/PAT)
        Pipe->>DB: Upsert NotificationLog(sent|failed)
    end
    Pipe->>DB: Finalize ScrapeRun(completed, metrics)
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
│       │   ├── config.py             # Pydantic BaseSettings (.env) & YAML profile loader
│       │   ├── exceptions.py         # Domain exceptions (LeadNotFoundError, StorageError, etc.)
│       │   ├── logging.py            # UTC structured logging
│       │   ├── rate_limit.py         # Dual-tier Airtable rate limiter (5 RPS/base, 50 RPS/PAT)
│       │   └── security.py           # Optional X-API-Key dependency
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
│       │   └── routes/               # /api/health, /api/leads, /api/stats, /api/pipeline/run, /api/runs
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
| `HOT_LEAD_SCORE_THRESHOLD` | `7` | Minimum score (`1–10`) triggering Telegram/Airtable notifications |
| `LLM_PROVIDER` | `openai` | `openai` (Structured Outputs, `temperature=0.0`) or `mock` (offline deterministic) |
| `OPENAI_BASE_URL` | *(empty)* | Optional OpenAI-compatible endpoint (OpenRouter, Groq, Ollama, etc.) |
| `SCRAPE_INTERVAL_MINUTES` | `30` | APScheduler background interval |
| `API_KEY` | *(empty)* | Optional `X-API-Key` secret protecting `POST /api/pipeline/run` and `PATCH /api/leads/{id}/status` |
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
| `GET` | `/api/leads` | Public | Paginated leads (`qualified_only`, `min_score`, `crm_status`, `source`, `search`) |
| `GET` | `/api/leads/{id}` | Public | Lead detail + `notification_logs` |
| `PATCH` | `/api/leads/{id}/status` | Optional `X-API-Key` | Update CRM status (`new`, `contacted`, `rejected`) |
| `GET` | `/api/stats` | Public | KPI aggregates & latest `ScrapeRun` |
| `POST` | `/api/pipeline/run` | Optional `X-API-Key` | Trigger manual pipeline run (`409 Conflict` if already running) |
| `GET` | `/api/runs` | Public | Recent pipeline execution audit history |

---

## Quality & Testing

```bash
# Lint & format verification
uv run ruff check .
uv run ruff format --check .

# Run full unit & API integration test suite (no external API keys required)
uv run pytest -v
```
