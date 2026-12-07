"""Integration tests for PipelineService orchestration, deduplication, and budget capping."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.collectors.base import BaseCollector, RawPost
from app.core.config import Settings
from app.db.models import Lead, NotificationLog, NotificationStatus, ProcessingStatus, RunStatus
from app.filters import PreFilter
from app.llm.base import BaseLLMQualifier
from app.notifiers.base import BaseNotifier, NotificationResult
from app.schemas.lead import HotLeadPayload, LeadQualification
from app.services import PipelineAlreadyRunningError, PipelineService

NOW = datetime.now(UTC)


def _post(
    external_id: str,
    *,
    title: str,
    body: str,
    minutes_ago: int = 10,
    source: str = "hackernews",
) -> RawPost:
    return RawPost(
        source=source,
        source_channel="Ask HN" if source == "hackernews" else "RemoteOK",
        external_id=external_id,
        url=f"https://example.com/{external_id}",
        author="founder",
        title=title,
        body=body,
        published_at=NOW - timedelta(minutes=minutes_ago),
    )


class _StubCollector(BaseCollector):
    source_name = "stub"

    def __init__(self, posts: list[RawPost]) -> None:
        self.posts = posts

    async def fetch_posts(self, client: httpx.AsyncClient, *, since: datetime) -> list[RawPost]:
        return list(self.posts)


class _SpyQualifier(BaseLLMQualifier):
    model_name = "spy-llm"

    def __init__(
        self, scores_by_id: dict[str, int] | None = None, fail_ids: set[str] | None = None
    ):
        self.calls: list[str] = []
        self._scores = scores_by_id or {}
        self._fail_ids = fail_ids or set()

    async def qualify(self, post: RawPost) -> LeadQualification:
        self.calls.append(post.external_id)
        if post.external_id in self._fail_ids:
            raise RuntimeError("Simulated LLM failure")
        score = self._scores.get(post.external_id, 8)
        return LeadQualification(
            score=score,
            pain_summary=f"Needs AI automation for {post.title[:40]}",
            budget_stage_estimate="Active B2B budget",
            pitch_draft=f"Hi — Robomate can help with {post.external_id}." if score >= 6 else None,
            qualification_reasoning="Matched spy scoring criteria.",
        )


class _SpyNotifier(BaseNotifier):
    def __init__(self, channel: str, *, succeed: bool = True) -> None:
        self.channel_name = channel
        self.succeed = succeed
        self.sent_ids: list[int] = []

    async def send(self, client: httpx.AsyncClient, lead: HotLeadPayload) -> NotificationResult:
        self.sent_ids.append(lead.id)
        if self.succeed:
            return NotificationResult(
                channel=self.channel_name,
                success=True,
                external_record_id=f"{self.channel_name}_rec_{lead.id}",
            )
        return NotificationResult(
            channel=self.channel_name,
            success=False,
            error_message="Simulated delivery failure",
        )


async def test_pipeline_deduplicates_across_runs_without_reinvoking_llm(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    posts = [
        _post(
            "noise_1",
            title="[For Hire] Freelance AI Developer",
            body="Hire me for FastAPI and RAG pipelines.",
        ),
        _post(
            "valid_1",
            title="Ask HN: Seeking freelancer for AI agent & n8n workflow automation",
            body="Need an AI contractor to automate our support triage.",
        ),
    ]
    qualifier = _SpyQualifier()
    notifier = _SpyNotifier("telegram")
    settings = Settings(llm_provider="mock", max_posts_per_run=10)

    async with httpx.AsyncClient() as client:
        service = PipelineService(
            settings=settings,
            session_factory=session_factory,
            http_client=client,
            collectors=[_StubCollector(posts)],
            pre_filter=PreFilter.from_settings(settings),
            llm_qualifier=qualifier,
            notifiers=[notifier],
        )

        run1 = await service.run()
        run2 = await service.run()

    assert run1.status == RunStatus.COMPLETED
    assert run1.fetched_count == 2
    assert run1.new_posts_count == 2
    assert run1.pre_filtered_count == 1
    assert run1.qualified_count == 1
    assert run1.hot_leads_count == 1
    assert run1.notified_count == 1

    assert run2.new_posts_count == 0
    assert run2.pre_filtered_count == 0
    assert run2.qualified_count == 0
    assert qualifier.calls == ["valid_1"]
    assert len(notifier.sent_ids) == 1


async def test_max_posts_per_run_applies_after_dedup_and_pre_filter(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    posts = [
        _post("noise_1", title="[For Hire] AI Dev", body="Seeking work in LLM engineering."),
        _post("noise_2", title="[For Hire] Python Dev", body="Available for hire on FastAPI."),
        _post("noise_3", title="Show HN: My RAG side project", body="I built a demo tool."),
        _post(
            "valid_newest",
            title="Seeking freelancer for AI agent automation",
            body="Need n8n and OpenAI workflow automation.",
            minutes_ago=5,
        ),
        _post(
            "valid_middle",
            title="Looking for a freelancer for RAG chatbot",
            body="Need LangChain and FastAPI workflow automation.",
            minutes_ago=15,
        ),
        _post(
            "valid_oldest",
            title="Need a developer for LLM data extraction",
            body="Automate our manual invoice workflow with Python.",
            minutes_ago=30,
        ),
    ]
    qualifier = _SpyQualifier()
    settings = Settings(llm_provider="mock", max_posts_per_run=2)

    async with httpx.AsyncClient() as client:
        service = PipelineService(
            settings=settings,
            session_factory=session_factory,
            http_client=client,
            collectors=[_StubCollector(posts)],
            pre_filter=PreFilter.from_settings(settings),
            llm_qualifier=qualifier,
            notifiers=[],
        )

        run1 = await service.run()
        assert run1.fetched_count == 6
        assert run1.new_posts_count == 6
        assert run1.pre_filtered_count == 3
        assert run1.qualified_count == 2
        assert run1.budget_deferred_count == 1
        assert qualifier.calls == ["valid_newest", "valid_middle"]

        # Second run picks up only the 1 deferred post (the 5 others are already persisted).
        run2 = await service.run()
        assert run2.fetched_count == 6
        assert run2.new_posts_count == 1
        assert run2.pre_filtered_count == 0
        assert run2.qualified_count == 1
        assert run2.budget_deferred_count == 0
        assert qualifier.calls == ["valid_newest", "valid_middle", "valid_oldest"]


async def test_hot_lead_notifications_and_idempotency(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    posts = [
        _post(
            "hot_1",
            title="Seeking freelancer for AI agent automation",
            body="Urgent paid project for RAG + n8n automation.",
            minutes_ago=5,
        ),
        _post(
            "warm_1",
            title="Need a developer for Python automation",
            body="Small scripting task with OpenAI.",
            minutes_ago=10,
        ),
    ]
    qualifier = _SpyQualifier(scores_by_id={"hot_1": 9, "warm_1": 6})
    telegram = _SpyNotifier("telegram", succeed=True)
    airtable = _SpyNotifier("airtable", succeed=False)
    settings = Settings(llm_provider="mock", hot_lead_score_threshold=7)

    async with httpx.AsyncClient() as client:
        service = PipelineService(
            settings=settings,
            session_factory=session_factory,
            http_client=client,
            collectors=[_StubCollector(posts)],
            pre_filter=PreFilter.from_settings(settings),
            llm_qualifier=qualifier,
            notifiers=[telegram, airtable],
        )
        run = await service.run()

        assert run.hot_leads_count == 1
        assert run.notified_count == 1
        assert run.error_count == 1

        # Retry dispatch on the same hot lead: Telegram (SENT) must be skipped; Airtable retried.
        airtable.succeed = True
        async with session_factory() as session:
            hot_lead = (
                await session.execute(select(Lead).where(Lead.external_id == "hot_1"))
            ).scalar_one()
            retried = await service._dispatch_notifications(session, [hot_lead], [])
            logs = (await session.execute(select(NotificationLog))).scalars().all()

        assert retried == 1
        assert len(telegram.sent_ids) == 1
        assert len(airtable.sent_ids) == 2
        assert {log.channel: log.status for log in logs} == {
            "telegram": NotificationStatus.SENT,
            "airtable": NotificationStatus.SENT,
        }


async def test_pipeline_records_llm_error_and_continues(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    posts = [
        _post(
            "bad_1",
            title="Seeking freelancer for AI agent",
            body="Automate workflows with LLM.",
            minutes_ago=5,
        ),
        _post(
            "good_2",
            title="Seeking freelancer for RAG automation",
            body="Automate support workflows with OpenAI.",
            minutes_ago=10,
        ),
    ]
    qualifier = _SpyQualifier(fail_ids={"bad_1"})
    settings = Settings(llm_provider="mock")

    async with httpx.AsyncClient() as client:
        service = PipelineService(
            settings=settings,
            session_factory=session_factory,
            http_client=client,
            collectors=[_StubCollector(posts)],
            pre_filter=PreFilter.from_settings(settings),
            llm_qualifier=qualifier,
            notifiers=[],
        )
        run = await service.run()

    assert run.status == RunStatus.COMPLETED
    assert run.qualified_count == 1
    assert run.error_count == 1

    async with session_factory() as session:
        rows = (await session.execute(select(Lead).order_by(Lead.external_id))).scalars().all()
        assert {row.external_id: row.processing_status for row in rows} == {
            "bad_1": ProcessingStatus.LLM_ERROR,
            "good_2": ProcessingStatus.QUALIFIED,
        }

    # Recover LLM and re-run: bad_1 must be retried and updated in place without duplicates.
    qualifier._fail_ids.clear()
    async with httpx.AsyncClient() as client:
        service_retry = PipelineService(
            settings=settings,
            session_factory=session_factory,
            http_client=client,
            collectors=[_StubCollector(posts)],
            pre_filter=PreFilter.from_settings(settings),
            llm_qualifier=qualifier,
            notifiers=[],
        )
        run2 = await service_retry.run()

    assert run2.new_posts_count == 1
    assert run2.qualified_count == 1
    assert run2.error_count == 0

    async with session_factory() as session:
        rows = (await session.execute(select(Lead).order_by(Lead.external_id))).scalars().all()
        assert len(rows) == 2
        assert {row.external_id: row.processing_status for row in rows} == {
            "bad_1": ProcessingStatus.QUALIFIED,
            "good_2": ProcessingStatus.QUALIFIED,
        }


async def test_pipeline_rejects_overlapping_run(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    started = asyncio.Event()
    release = asyncio.Event()

    class _SlowCollector(BaseCollector):
        source_name = "slow"

        async def fetch_posts(
            self,
            client: httpx.AsyncClient,
            *,
            since: datetime,
        ) -> list[RawPost]:
            started.set()
            await release.wait()
            return []

    settings = Settings(llm_provider="mock")
    async with httpx.AsyncClient() as client:
        service = PipelineService(
            settings=settings,
            session_factory=session_factory,
            http_client=client,
            collectors=[_SlowCollector()],
            pre_filter=PreFilter.from_settings(settings),
            llm_qualifier=_SpyQualifier(),
            notifiers=[],
        )

        first_task = asyncio.create_task(service.run())
        await started.wait()

        with pytest.raises(PipelineAlreadyRunningError):
            await service.run()

        release.set()
        run = await first_task
        assert run.status == RunStatus.COMPLETED
