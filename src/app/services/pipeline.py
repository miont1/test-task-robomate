"""End-to-end autonomous lead ingestion, filtering, AI qualification, and notification service."""

from __future__ import annotations

import asyncio
from collections import defaultdict
from collections.abc import Sequence
from contextlib import suppress
from datetime import UTC, datetime, timedelta

import httpx
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.collectors.base import BaseCollector, RawPost
from app.core.config import Settings
from app.core.exceptions import PipelineAlreadyRunningError, StorageError
from app.core.logging import get_logger
from app.db.models import (
    CRMStatus,
    Lead,
    NotificationLog,
    NotificationStatus,
    ProcessingStatus,
    RunStatus,
    RunTrigger,
    ScrapeRun,
)
from app.filters.pre_filter import PreFilter
from app.llm.base import BaseLLMQualifier
from app.notifiers.base import BaseNotifier
from app.schemas.lead import HotLeadPayload
from app.schemas.run import ScrapeRunRead

logger = get_logger(__name__)


class PipelineService:
    """Orchestrate collection, DB deduplication, pre-filtering, LLM scoring, and alerts."""

    def __init__(
        self,
        *,
        settings: Settings,
        session_factory: async_sessionmaker[AsyncSession],
        http_client: httpx.AsyncClient,
        collectors: Sequence[BaseCollector],
        pre_filter: PreFilter,
        llm_qualifier: BaseLLMQualifier,
        notifiers: Sequence[BaseNotifier],
    ) -> None:
        self._settings = settings
        self._session_factory = session_factory
        self._http_client = http_client
        self._collectors = list(collectors)
        self._pre_filter = pre_filter
        self._llm_qualifier = llm_qualifier
        self._notifiers = list(notifiers)
        self._run_lock = asyncio.Lock()

    @property
    def is_running(self) -> bool:
        """Return True while a pipeline execution holds the run lock."""
        return self._run_lock.locked()

    async def _collect_all(
        self,
        *,
        since: datetime,
        errors: list[str],
    ) -> list[RawPost]:
        """Run all enabled collectors and deduplicate in memory by (source, external_id)."""
        seen_keys: set[tuple[str, str]] = set()
        collected: list[RawPost] = []

        for collector in self._collectors:
            try:
                posts = await collector.fetch_posts(self._http_client, since=since)
            except Exception as exc:
                logger.exception(
                    "Collector '%s' raised an unexpected error: %s",
                    collector.source_name,
                    exc,
                )
                errors.append(f"collector:{collector.source_name}: {exc}")
                continue

            for post in posts:
                key = (post.source, post.external_id)
                if key in seen_keys:
                    continue
                seen_keys.add(key)
                collected.append(post)

        return collected

    async def _filter_new_posts(
        self,
        session: AsyncSession,
        posts: list[RawPost],
    ) -> list[RawPost]:
        """Return only posts that do not already exist in the leads table."""
        if not posts:
            return []

        by_source: dict[str, list[str]] = defaultdict(list)
        for post in posts:
            by_source[post.source].append(post.external_id)

        existing_keys: set[tuple[str, str]] = set()
        chunk_size = 500
        for source, ext_ids in by_source.items():
            for idx in range(0, len(ext_ids), chunk_size):
                chunk = ext_ids[idx : idx + chunk_size]
                stmt = select(Lead.external_id).where(
                    Lead.source == source,
                    Lead.external_id.in_(chunk),
                    Lead.processing_status != ProcessingStatus.LLM_ERROR,
                )
                rows = (await session.execute(stmt)).scalars().all()
                for ext_id in rows:
                    existing_keys.add((source, ext_id))

        return [post for post in posts if (post.source, post.external_id) not in existing_keys]

    @staticmethod
    def _build_lead_record(
        post: RawPost,
        *,
        processing_status: ProcessingStatus,
        scrape_run_id: int,
        filter_reason: str | None = None,
        score: int | None = None,
        pain_summary: str | None = None,
        budget_stage_estimate: str | None = None,
        pitch_draft: str | None = None,
        qualification_reasoning: str | None = None,
        llm_model: str | None = None,
    ) -> Lead:
        """Create an ORM Lead instance from a RawPost and pipeline outcome."""
        return Lead(
            source=post.source[:50],
            source_channel=post.source_channel[:120] if post.source_channel else None,
            external_id=post.external_id[:255],
            url=post.url[:1024],
            author=post.author[:150] if post.author else None,
            title=post.title[:500],
            body=post.body,
            published_at=post.published_at,
            fetched_at=datetime.now(UTC),
            processing_status=processing_status,
            filter_reason=filter_reason[:255] if filter_reason else None,
            score=score,
            pain_summary=pain_summary,
            budget_stage_estimate=budget_stage_estimate[:255] if budget_stage_estimate else None,
            pitch_draft=pitch_draft,
            qualification_reasoning=qualification_reasoning,
            llm_model=llm_model[:100] if llm_model else None,
            crm_status=CRMStatus.NEW,
            raw_metadata=post.raw_metadata,
            scrape_run_id=scrape_run_id,
        )

    async def _upsert_lead_record(
        self,
        session: AsyncSession,
        post: RawPost,
        *,
        processing_status: ProcessingStatus,
        scrape_run_id: int,
        filter_reason: str | None = None,
        score: int | None = None,
        pain_summary: str | None = None,
        budget_stage_estimate: str | None = None,
        pitch_draft: str | None = None,
        qualification_reasoning: str | None = None,
        llm_model: str | None = None,
    ) -> Lead:
        """Insert a new Lead or update an existing LLM_ERROR row on retry."""
        existing = (
            await session.execute(
                select(Lead).where(
                    Lead.source == post.source[:50],
                    Lead.external_id == post.external_id[:255],
                )
            )
        ).scalar_one_or_none()

        if existing is None:
            lead = self._build_lead_record(
                post,
                processing_status=processing_status,
                scrape_run_id=scrape_run_id,
                filter_reason=filter_reason,
                score=score,
                pain_summary=pain_summary,
                budget_stage_estimate=budget_stage_estimate,
                pitch_draft=pitch_draft,
                qualification_reasoning=qualification_reasoning,
                llm_model=llm_model,
            )
            session.add(lead)
            return lead

        existing.fetched_at = datetime.now(UTC)
        existing.processing_status = processing_status
        existing.filter_reason = filter_reason[:255] if filter_reason else None
        existing.score = score
        existing.pain_summary = pain_summary
        existing.budget_stage_estimate = (
            budget_stage_estimate[:255] if budget_stage_estimate else None
        )
        existing.pitch_draft = pitch_draft
        existing.qualification_reasoning = qualification_reasoning
        existing.llm_model = llm_model[:100] if llm_model else None
        existing.scrape_run_id = scrape_run_id
        return existing

    async def _dispatch_notifications(
        self,
        session: AsyncSession,
        hot_leads: list[Lead],
        errors: list[str],
    ) -> int:
        """Send hot leads to active notifiers idempotently using notification_logs."""
        if not hot_leads or not self._notifiers:
            return 0

        notified_count = 0
        for lead in hot_leads:
            existing_logs = {
                log.channel: log
                for log in (
                    await session.execute(
                        select(NotificationLog).where(NotificationLog.lead_id == lead.id)
                    )
                )
                .scalars()
                .all()
            }

            payload = HotLeadPayload.model_validate(lead)
            for notifier in self._notifiers:
                channel = notifier.channel_name
                existing = existing_logs.get(channel)
                if existing is not None and existing.status == NotificationStatus.SENT:
                    continue

                result = await notifier.send(self._http_client, payload)
                now = datetime.now(UTC)
                if result.success:
                    status = NotificationStatus.SENT
                    notified_count += 1
                else:
                    status = NotificationStatus.FAILED
                    errors.append(
                        f"notifier:{channel}:lead={lead.id}: {result.error_message or 'failed'}"
                    )

                if existing is not None:
                    existing.status = status
                    existing.external_record_id = result.external_record_id
                    existing.error_message = result.error_message
                    existing.sent_at = now
                else:
                    session.add(
                        NotificationLog(
                            lead_id=lead.id,
                            channel=channel,
                            status=status,
                            external_record_id=result.external_record_id,
                            error_message=result.error_message,
                            sent_at=now,
                        )
                    )
                await session.commit()

        return notified_count

    async def run(self, *, trigger: RunTrigger = RunTrigger.MANUAL) -> ScrapeRunRead:
        """Execute one full lead-generation pipeline run under an overlap lock."""
        if self._run_lock.locked():
            raise PipelineAlreadyRunningError("A pipeline run is already in progress.")

        async with self._run_lock:
            errors: list[str] = []
            async with self._session_factory() as session:
                scrape_run = ScrapeRun(
                    trigger=trigger,
                    status=RunStatus.RUNNING,
                    started_at=datetime.now(UTC),
                )
                session.add(scrape_run)
                await session.commit()
                await session.refresh(scrape_run)
                run_id = scrape_run.id

            try:
                now = datetime.now(UTC)
                since = now - timedelta(hours=self._settings.freshness_hours)
                fetched_posts = await self._collect_all(since=since, errors=errors)

                async with self._session_factory() as session:
                    scrape_run = await session.get(ScrapeRun, run_id)
                    assert scrape_run is not None
                    scrape_run.fetched_count = len(fetched_posts)

                    new_posts = await self._filter_new_posts(session, fetched_posts)
                    scrape_run.new_posts_count = len(new_posts)

                    candidates: list[RawPost] = []
                    for post in new_posts:
                        filter_res = self._pre_filter.evaluate(post, now=now)
                        if filter_res.passed:
                            candidates.append(post)
                        else:
                            session.add(
                                self._build_lead_record(
                                    post,
                                    processing_status=ProcessingStatus.FILTERED_OUT,
                                    filter_reason=filter_res.reason,
                                    scrape_run_id=run_id,
                                )
                            )
                            scrape_run.pre_filtered_count += 1

                    # Enforce MAX_POSTS_PER_RUN strictly AFTER DB deduplication and PreFilter.
                    # Deferred posts are not persisted yet so the next run picks them up.
                    candidates.sort(key=lambda item: item.published_at, reverse=True)
                    to_qualify = candidates[: self._settings.max_posts_per_run]
                    deferred = candidates[self._settings.max_posts_per_run :]
                    scrape_run.budget_deferred_count = len(deferred)
                    await session.commit()

                hot_leads: list[Lead] = []
                qualified_count = 0
                hot_leads_count = 0

                for post in to_qualify:
                    try:
                        qualification = await self._llm_qualifier.qualify(post)
                    except Exception as exc:
                        err_detail = f"{exc} ({exc.__cause__})" if exc.__cause__ else str(exc)
                        logger.warning(
                            "LLM qualification failed for %s/%s: %s",
                            post.source,
                            post.external_id,
                            err_detail,
                        )
                        errors.append(f"llm:{post.source}/{post.external_id}: {err_detail}")
                        async with self._session_factory() as session:
                            await self._upsert_lead_record(
                                session,
                                post,
                                processing_status=ProcessingStatus.LLM_ERROR,
                                filter_reason=err_detail[:255],
                                scrape_run_id=run_id,
                            )
                            await session.commit()
                        continue

                    async with self._session_factory() as session:
                        lead = await self._upsert_lead_record(
                            session,
                            post,
                            processing_status=ProcessingStatus.QUALIFIED,
                            score=qualification.score,
                            pain_summary=qualification.pain_summary,
                            budget_stage_estimate=qualification.budget_stage_estimate,
                            pitch_draft=qualification.pitch_draft,
                            qualification_reasoning=qualification.qualification_reasoning,
                            llm_model=self._llm_qualifier.model_name,
                            scrape_run_id=run_id,
                        )
                        await session.commit()
                        await session.refresh(lead)

                        qualified_count += 1
                        if (
                            lead.score is not None
                            and lead.score >= self._settings.hot_lead_score_threshold
                        ):
                            hot_leads.append(lead)
                            hot_leads_count += 1

                async with self._session_factory() as session:
                    notified_count = await self._dispatch_notifications(
                        session,
                        hot_leads,
                        errors,
                    )

                    scrape_run = await session.get(ScrapeRun, run_id)
                    assert scrape_run is not None
                    scrape_run.qualified_count = qualified_count
                    scrape_run.hot_leads_count = hot_leads_count
                    scrape_run.notified_count = notified_count
                    scrape_run.error_count = len(errors)
                    scrape_run.error_summary = "\n".join(errors)[:4000] if errors else None
                    scrape_run.status = RunStatus.COMPLETED
                    scrape_run.finished_at = datetime.now(UTC)
                    await session.commit()
                    await session.refresh(scrape_run)

                    logger.info(
                        "Pipeline run #%d completed (%s): fetched=%d new=%d filtered=%d "
                        "deferred=%d qualified=%d hot=%d notified=%d errors=%d",
                        scrape_run.id,
                        trigger.value,
                        scrape_run.fetched_count,
                        scrape_run.new_posts_count,
                        scrape_run.pre_filtered_count,
                        scrape_run.budget_deferred_count,
                        scrape_run.qualified_count,
                        scrape_run.hot_leads_count,
                        scrape_run.notified_count,
                        scrape_run.error_count,
                    )
                    return ScrapeRunRead.model_validate(scrape_run)

            except Exception as exc:
                logger.exception("Pipeline run #%d failed fatally: %s", run_id, exc)
                with suppress(SQLAlchemyError):
                    async with self._session_factory() as session:
                        scrape_run = await session.get(ScrapeRun, run_id)
                        if scrape_run is not None:
                            scrape_run.status = RunStatus.FAILED
                            scrape_run.error_count = max(1, len(errors) + 1)
                            scrape_run.error_summary = "\n".join([*errors, str(exc)])[:4000]
                            scrape_run.finished_at = datetime.now(UTC)
                            await session.commit()
                if isinstance(exc, SQLAlchemyError):
                    raise StorageError("Failed to persist pipeline run state.") from exc
                raise
