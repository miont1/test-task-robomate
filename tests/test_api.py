"""End-to-end API integration tests for FastAPI routes, auth, and lifespan."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx

from app.collectors.base import BaseCollector, RawPost
from app.core.config import Settings, load_company_profile
from app.db import Base, create_engine
from app.llm import MockLLMQualifier
from app.main import create_app
from app.notifiers.base import BaseNotifier, NotificationResult

NOW = datetime.now(UTC)


class _APICollector(BaseCollector):
    source_name = "hackernews"

    async def fetch_posts(self, client: httpx.AsyncClient, *, since: datetime) -> list[RawPost]:
        return [
            RawPost(
                source="hackernews",
                source_channel="Ask HN",
                external_id="api_hot_1",
                url="https://news.ycombinator.com/item?id=api_hot_1",
                author="cto_acme",
                title="Ask HN: Seeking freelancer for AI agent and n8n automation",
                body="We have a paid project budget to automate CRM triage with OpenAI and n8n.",
                published_at=NOW - timedelta(hours=1),
            ),
            RawPost(
                source="hackernews",
                source_channel="Ask HN: Who is hiring? (December 2026)",
                external_id="api_warm_2",
                url="https://news.ycombinator.com/item?id=api_warm_2",
                author="startup_beta",
                title="BetaLabs | Remote | Python FastAPI Automation Engineer",
                body="Automate internal data pipelines using Python and FastAPI.",
                published_at=NOW - timedelta(hours=2),
            ),
            RawPost(
                source="hackernews",
                source_channel="Ask HN",
                external_id="api_noise_3",
                url="https://news.ycombinator.com/item?id=api_noise_3",
                author="freelancer_x",
                title="[For Hire] Senior AI & RAG Engineer",
                body="Available for hire for LLM integrations and FastAPI.",
                published_at=NOW - timedelta(hours=3),
            ),
        ]


class _APINotifier(BaseNotifier):
    channel_name = "telegram"

    async def send(self, client: httpx.AsyncClient, lead) -> NotificationResult:
        return NotificationResult(
            channel=self.channel_name,
            success=True,
            external_record_id=f"tg_{lead.id}",
        )


async def _prepare_sqlite_file(db_path: Path) -> str:
    db_url = f"sqlite+aiosqlite:///{db_path.as_posix()}"
    engine = create_engine(db_url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    await engine.dispose()
    return db_url


async def test_api_end_to_end_crm_and_pipeline_flow(tmp_path: Path) -> None:
    db_url = await _prepare_sqlite_file(tmp_path / "api_open.db")
    settings = Settings(
        database_url=db_url,
        llm_provider="mock",
        api_key=None,
        hot_lead_score_threshold=7,
    )
    profile = load_company_profile(settings.company_profile_path)
    app = create_app(
        settings,
        enable_scheduler=False,
        collectors=[_APICollector()],
        llm_qualifier=MockLLMQualifier(profile=profile),
        notifiers=[_APINotifier()],
    )

    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            health = await client.get("/api/health")
            assert health.status_code == 200
            assert health.json() == {
                "status": "ok",
                "database": "ok",
                "scheduler_running": False,
                "llm_provider": "mock",
                "auth_required": False,
                "enabled_collectors": ["hackernews"],
                "active_notifiers": ["telegram"],
            }

            index_resp = await client.get("/")
            assert index_resp.status_code == 200
            assert "Robomate LeadGen" in index_resp.text

            js_resp = await client.get("/static/app.js")
            assert js_resp.status_code == 200
            assert "handleRunScrape" in js_resp.text

            run_resp = await client.post("/api/pipeline/run")
            assert run_resp.status_code == 200
            run_data = run_resp.json()
            assert run_data["trigger"] == "manual"
            assert run_data["status"] == "completed"
            assert run_data["fetched_count"] == 3
            assert run_data["pre_filtered_count"] == 1
            assert run_data["qualified_count"] == 2
            assert run_data["hot_leads_count"] == 1
            assert run_data["notified_count"] == 1

            runs_resp = await client.get("/api/runs")
            assert runs_resp.status_code == 200
            assert len(runs_resp.json()) == 1
            assert runs_resp.json()[0]["duration_seconds"] is not None

            qualified_resp = await client.get("/api/leads")
            assert qualified_resp.status_code == 200
            assert qualified_resp.json()["total"] == 2

            all_resp = await client.get("/api/leads", params={"qualified_only": "false"})
            assert all_resp.status_code == 200
            assert all_resp.json()["total"] == 3

            hot_only = await client.get("/api/leads", params={"min_score": 8, "search": "n8n"})
            assert hot_only.status_code == 200
            assert hot_only.json()["total"] == 1
            hot_lead = hot_only.json()["items"][0]
            assert hot_lead["notifications"][0]["channel"] == "telegram"
            assert hot_lead["notifications"][0]["status"] == "sent"

            lead_id = hot_lead["id"]
            detail = await client.get(f"/api/leads/{lead_id}")
            assert detail.status_code == 200
            assert detail.json()["id"] == lead_id

            missing = await client.get("/api/leads/99999")
            assert missing.status_code == 404

            patch_resp = await client.patch(
                f"/api/leads/{lead_id}/status",
                json={"crm_status": "contacted"},
            )
            assert patch_resp.status_code == 200
            assert patch_resp.json()["crm_status"] == "contacted"

            stats_resp = await client.get("/api/stats")
            assert stats_resp.status_code == 200
            stats = stats_resp.json()
            assert stats["total_posts_seen"] == 3
            assert stats["qualified_leads"] == 2
            assert stats["filtered_out_posts"] == 1
            assert stats["hot_leads"] == 1
            assert stats["by_crm_status"]["contacted"] == 1
            assert stats["by_crm_status"]["new"] == 1
            assert stats["last_run"]["id"] == run_data["id"]

            # Synthetic test notification (empty body)
            synth_notify = await client.post("/api/notifications/test")
            assert synth_notify.status_code == 200
            synth_body = synth_notify.json()
            assert synth_body["is_synthetic"] is True
            assert synth_body["lead_id"] == 0
            assert synth_body["results"][0]["channel"] == "telegram"
            assert synth_body["results"][0]["success"] is True

            # Existing lead test notification
            real_notify = await client.post(
                "/api/notifications/test",
                json={"lead_id": lead_id, "channel": "telegram"},
            )
            assert real_notify.status_code == 200
            assert real_notify.json()["is_synthetic"] is False
            assert real_notify.json()["lead_id"] == lead_id

            # Unknown channel -> 400
            bad_channel = await client.post(
                "/api/notifications/test",
                json={"channel": "airtable"},
            )
            assert bad_channel.status_code == 400

            # Missing lead -> 404
            missing_lead_notify = await client.post(
                "/api/notifications/test",
                json={"lead_id": 99999},
            )
            assert missing_lead_notify.status_code == 404


async def test_api_key_protects_mutations_and_scheduler_starts_cleanly(tmp_path: Path) -> None:
    db_url = await _prepare_sqlite_file(tmp_path / "api_auth.db")
    settings = Settings(
        database_url=db_url,
        llm_provider="mock",
        api_key="robomate-secret-token",
    )
    profile = load_company_profile(settings.company_profile_path)
    app = create_app(
        settings,
        enable_scheduler=True,
        collectors=[_APICollector()],
        llm_qualifier=MockLLMQualifier(profile=profile),
        notifiers=[],
    )

    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            health = await client.get("/api/health")
            assert health.status_code == 200
            assert health.json()["auth_required"] is True
            assert health.json()["scheduler_running"] is True

            # Security headers check on health response
            assert health.headers["x-content-type-options"] == "nosniff"
            assert health.headers["x-frame-options"] == "DENY"

            unauth_leads = await client.get("/api/leads")
            assert unauth_leads.status_code == 401

            unauth_stats = await client.get("/api/stats")
            assert unauth_stats.status_code == 401

            unauth_runs = await client.get("/api/runs")
            assert unauth_runs.status_code == 401

            unauth_run = await client.post("/api/pipeline/run")
            assert unauth_run.status_code == 401

            wrong_key_run = await client.post(
                "/api/pipeline/run",
                headers={"X-API-Key": "wrong"},
            )
            assert wrong_key_run.status_code == 401

            non_ascii_key = await client.get(
                "/api/leads",
                headers=[(b"x-api-key", "секрет".encode())],
            )
            assert non_ascii_key.status_code == 401

            auth_headers = {"X-API-Key": "robomate-secret-token"}
            auth_run = await client.post(
                "/api/pipeline/run",
                headers=auth_headers,
            )
            assert auth_run.status_code == 200

            leads_resp = await client.get("/api/leads", headers=auth_headers)
            assert leads_resp.status_code == 200
            leads = leads_resp.json()["items"]
            lead_id = leads[0]["id"]

            lead_detail = await client.get(f"/api/leads/{lead_id}", headers=auth_headers)
            assert lead_detail.status_code == 200

            stats_auth = await client.get("/api/stats", headers=auth_headers)
            assert stats_auth.status_code == 200

            runs_auth = await client.get("/api/runs", headers=auth_headers)
            assert runs_auth.status_code == 200

            unauth_patch = await client.patch(
                f"/api/leads/{lead_id}/status",
                json={"crm_status": "rejected"},
            )
            assert unauth_patch.status_code == 401

            auth_patch = await client.patch(
                f"/api/leads/{lead_id}/status",
                headers=auth_headers,
                json={"crm_status": "rejected"},
            )
            assert auth_patch.status_code == 200
            assert auth_patch.json()["crm_status"] == "rejected"

            missing_patch = await client.patch(
                "/api/leads/99999/status",
                headers=auth_headers,
                json={"crm_status": "contacted"},
            )
            assert missing_patch.status_code == 404
            assert "Lead 99999 not found" in missing_patch.json()["detail"]

            unauth_notify = await client.post("/api/notifications/test")
            assert unauth_notify.status_code == 401

            no_notifiers_resp = await client.post(
                "/api/notifications/test",
                headers=auth_headers,
            )
            assert no_notifiers_resp.status_code == 400
            assert "No active notification channels" in no_notifiers_resp.json()["detail"]

            # Simulate broken DB path to verify DatabaseUnavailableError -> degraded health.
            app.state.lead_service._session_factory = lambda: (_ for _ in ()).throw(
                OSError("DB offline")
            )
            degraded = await client.get("/api/health")
            assert degraded.status_code == 200
            assert degraded.json()["status"] == "degraded"
            assert degraded.json()["database"] == "error"


def test_production_mode_requires_api_key() -> None:
    import pytest
    from pydantic import ValidationError

    with pytest.raises(ValidationError, match="API_KEY"):
        Settings(_env_file=None, app_env="production", api_key=None)
