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
from app.core.exceptions import (
    NotificationChannelUnavailableError,
    PipelineAlreadyRunningError,
    StorageError,
)
from app.core.http import redact_secrets, sanitize_error_message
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
from app.schemas.lead import HotLeadPayload, LeadQualification, NotificationResult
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

    def _secrets_to_redact(self) -> tuple[str, ...]:
        """Collect configured secret strings for defensive error redaction."""
        candidates = (
            self._settings.api_key,
            self._settings.openai_api_key,
            self._settings.telegram_bot_token,
            self._settings.airtable_api_key,
        )
        return tuple(s.get_secret_value() for s in candidates if s is not None)

    async def mark_stale_running_runs_failed(self) -> int:
        """Mark leftover RUNNING ScrapeRun rows from previous crashes as FAILED."""
        async with self._session_factory() as session:
            stale_runs = (
                (
                    await session.execute(
                        select(ScrapeRun).where(ScrapeRun.status == RunStatus.RUNNING)
                    )
                )
                .scalars()
                .all()
            )
            if not stale_runs:
                return 0

            now = datetime.now(UTC)
            for run in stale_runs:
                run.status = RunStatus.FAILED
                run.finished_at = now
                run.error_count = max(1, run.error_count)
                suffix = "Interrupted by process shutdown or restart."
                run.error_summary = (
                    f"{run.error_summary}\n{suffix}"[:4000] if run.error_summary else suffix
                )
            await session.commit()
            logger.warning("Marked %d stale RUNNING scrape run(s) as FAILED.", len(stale_runs))
            return len(stale_runs)

    async def _collect_all(
        self,
        *,
        since: datetime,
        errors: list[str],
    ) -> list[RawPost]:
        """Run all enabled collectors concurrently and deduplicate in memory."""
        if not self._collectors:
            return []

        outcomes = await asyncio.gather(
            *(
                collector.fetch_posts(self._http_client, since=since)
                for collector in self._collectors
            ),
            return_exceptions=True,
        )

        seen_keys: set[tuple[str, str]] = set()
        collected: list[RawPost] = []
        secrets = self._secrets_to_redact()

        for collector, outcome in zip(self._collectors, outcomes, strict=True):
            if isinstance(outcome, BaseException):
                if not isinstance(outcome, Exception):
                    raise outcome
                safe_err = sanitize_error_message(outcome, secrets_to_redact=secrets)
                logger.exception(
                    "Collector '%s' raised an unexpected error: %s",
                    collector.source_name,
                    safe_err,
                )
                errors.append(f"collector:{collector.source_name}: {safe_err}")
                continue

            for post in outcome:
                key = (post.source[:50], post.external_id[:255])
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
        """Return only posts that do not already exist in leads (except LLM_ERROR retries)."""
        if not posts:
            return []

        by_source: dict[str, list[str]] = defaultdict(list)
        for post in posts:
            by_source[post.source[:50]].append(post.external_id[:255])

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

        return [
            post
            for post in posts
            if (post.source[:50], post.external_id[:255]) not in existing_keys
        ]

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
        """Insert a new Lead or update an existing row (e.g. LLM_ERROR retry)."""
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

        existing.source_channel = post.source_channel[:120] if post.source_channel else None
        existing.url = post.url[:1024]
        existing.author = post.author[:150] if post.author else None
        existing.title = post.title[:500]
        existing.body = post.body
        existing.published_at = post.published_at
        existing.raw_metadata = post.raw_metadata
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

    async def _create_run_record(self, trigger: RunTrigger) -> int:
        """Create and persist an initial RUNNING ScrapeRun audit row."""
        async with self._session_factory() as session:
            scrape_run = ScrapeRun(
                trigger=trigger,
                status=RunStatus.RUNNING,
                started_at=datetime.now(UTC),
            )
            session.add(scrape_run)
            await session.commit()
            await session.refresh(scrape_run)
            return scrape_run.id

    async def _pre_filter_and_budget(
        self,
        *,
        run_id: int,
        fetched_posts: list[RawPost],
        now: datetime,
    ) -> list[RawPost]:
        """Deduplicate against DB, persist pre-filtered noise, and slice by MAX_POSTS_PER_RUN."""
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
                    await self._upsert_lead_record(
                        session,
                        post,
                        processing_status=ProcessingStatus.FILTERED_OUT,
                        filter_reason=filter_res.reason,
                        scrape_run_id=run_id,
                    )
                    scrape_run.pre_filtered_count += 1

            # Enforce MAX_POSTS_PER_RUN strictly AFTER DB deduplication and PreFilter.
            # Deferred posts are not persisted yet so the next run picks them up.
            candidates.sort(key=lambda item: item.published_at, reverse=True)
            to_qualify = candidates[: self._settings.max_posts_per_run]
            deferred = candidates[self._settings.max_posts_per_run :]
            scrape_run.budget_deferred_count = len(deferred)
            await session.commit()
            return to_qualify

    async def _qualify_candidates(
        self,
        posts: list[RawPost],
    ) -> list[tuple[RawPost, LeadQualification | None, str | None]]:
        """Qualify candidates concurrently bounded by settings.llm_concurrency."""
        if not posts:
            return []

        semaphore = asyncio.Semaphore(self._settings.llm_concurrency)
        secrets = self._secrets_to_redact()

        async def _qualify_one(
            post: RawPost,
        ) -> tuple[RawPost, LeadQualification | None, str | None]:
            async with semaphore:
                try:
                    qualification = await self._llm_qualifier.qualify(post)
                except Exception as exc:
                    safe_err = sanitize_error_message(exc, secrets_to_redact=secrets)
                    logger.warning(
                        "LLM qualification failed for %s/%s: %s",
                        post.source,
                        post.external_id,
                        safe_err,
                    )
                    return post, None, safe_err
                return post, qualification, None

        return list(await asyncio.gather(*(_qualify_one(post) for post in posts)))

    async def _persist_qualification_results(
        self,
        *,
        run_id: int,
        results: list[tuple[RawPost, LeadQualification | None, str | None]],
        errors: list[str],
    ) -> tuple[list[Lead], int, int]:
        """Persist LLM outcomes in DB and return (hot_leads, qualified_count, hot_leads_count)."""
        if not results:
            return [], 0, 0

        hot_leads: list[Lead] = []
        qualified_leads: list[Lead] = []
        qualified_count = 0
        hot_leads_count = 0

        async with self._session_factory() as session:
            for post, qualification, err_detail in results:
                if qualification is None:
                    errors.append(
                        f"llm:{post.source}/{post.external_id}: {err_detail or 'unknown error'}"
                    )
                    await self._upsert_lead_record(
                        session,
                        post,
                        processing_status=ProcessingStatus.LLM_ERROR,
                        filter_reason=(err_detail or "LLM qualification failed")[:255],
                        scrape_run_id=run_id,
                    )
                    continue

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
                qualified_leads.append(lead)
                qualified_count += 1

            await session.commit()
            for lead in qualified_leads:
                await session.refresh(lead)
                if lead.score is not None and lead.score >= self._settings.hot_lead_score_threshold:
                    hot_leads.append(lead)
                    hot_leads_count += 1

        return hot_leads, qualified_count, hot_leads_count

    async def _fetch_retryable_failed_hot_leads(
        self,
        session: AsyncSession,
        *,
        exclude_ids: set[int],
    ) -> list[Lead]:
        """Load previously qualified hot leads whose notification attempt previously failed."""
        if not self._notifiers:
            return []

        active_channels = [notifier.channel_name for notifier in self._notifiers]
        failed_lead_ids_subq = (
            select(NotificationLog.lead_id)
            .where(
                NotificationLog.channel.in_(active_channels),
                NotificationLog.status == NotificationStatus.FAILED,
            )
            .distinct()
        )
        stmt = select(Lead).where(
            Lead.id.in_(failed_lead_ids_subq),
            Lead.processing_status == ProcessingStatus.QUALIFIED,
            Lead.score.is_not(None),
            Lead.score >= self._settings.hot_lead_score_threshold,
        )
        if exclude_ids:
            stmt = stmt.where(Lead.id.not_in(exclude_ids))
        return list((await session.execute(stmt)).scalars().all())

    async def _dispatch_notifications(
        self,
        session: AsyncSession,
        hot_leads: list[Lead],
        errors: list[str],
    ) -> int:
        """Send hot leads to active notifiers idempotently using batch-aware delivery."""
        if not hot_leads or not self._notifiers:
            return 0

        lead_ids = [lead.id for lead in hot_leads]
        existing_rows = (
            (
                await session.execute(
                    select(NotificationLog).where(NotificationLog.lead_id.in_(lead_ids))
                )
            )
            .scalars()
            .all()
        )
        existing_by_key: dict[tuple[int, str], NotificationLog] = {
            (row.lead_id, row.channel): row for row in existing_rows
        }
        payloads_by_id: dict[int, HotLeadPayload] = {
            lead.id: HotLeadPayload.model_validate(lead) for lead in hot_leads
        }
        secrets = self._secrets_to_redact()

        notified_count = 0
        for notifier in self._notifiers:
            channel = notifier.channel_name
            pending_leads: list[tuple[int, HotLeadPayload]] = []
            for lead_id in lead_ids:
                existing = existing_by_key.get((lead_id, channel))
                if existing is not None and existing.status == NotificationStatus.SENT:
                    continue
                pending_leads.append((lead_id, payloads_by_id[lead_id]))

            if not pending_leads:
                continue

            results = await notifier.send_batch(
                self._http_client,
                [item[1] for item in pending_leads],
            )
            now = datetime.now(UTC)

            for (lead_id, _payload), result in zip(pending_leads, results, strict=True):
                safe_error = (
                    redact_secrets(result.error_message, secrets)[:500]
                    if result.error_message
                    else None
                )
                if result.success:
                    status = NotificationStatus.SENT
                    notified_count += 1
                else:
                    status = NotificationStatus.FAILED
                    errors.append(f"notifier:{channel}:lead={lead_id}: {safe_error or 'failed'}")

                existing = existing_by_key.get((lead_id, channel))
                if existing is not None:
                    existing.status = status
                    existing.external_record_id = result.external_record_id
                    existing.error_message = safe_error
                    existing.sent_at = now
                else:
                    log = NotificationLog(
                        lead_id=lead_id,
                        channel=channel,
                        status=status,
                        external_record_id=result.external_record_id,
                        error_message=safe_error,
                        sent_at=now,
                    )
                    session.add(log)
                    existing_by_key[(lead_id, channel)] = log

            await session.commit()

        return notified_count

    async def _finalize_run(
        self,
        *,
        run_id: int,
        trigger: RunTrigger,
        hot_leads: list[Lead],
        qualified_count: int,
        hot_leads_count: int,
        errors: list[str],
    ) -> ScrapeRunRead:
        """Dispatch hot-lead notifications and mark the ScrapeRun COMPLETED."""
        secrets = self._secrets_to_redact()
        async with self._session_factory() as session:
            new_hot_ids = {lead.id for lead in hot_leads}
            retry_hot_leads = await self._fetch_retryable_failed_hot_leads(
                session,
                exclude_ids=new_hot_ids,
            )
            leads_to_notify = [*hot_leads, *retry_hot_leads]
            notified_count = await self._dispatch_notifications(
                session,
                leads_to_notify,
                errors,
            )

            scrape_run = await session.get(ScrapeRun, run_id)
            assert scrape_run is not None
            scrape_run.qualified_count = qualified_count
            scrape_run.hot_leads_count = hot_leads_count
            scrape_run.notified_count = notified_count
            scrape_run.error_count = len(errors)
            scrape_run.error_summary = (
                redact_secrets("\n".join(errors), secrets)[:4000] if errors else None
            )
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

    async def _mark_run_failed(
        self,
        *,
        run_id: int,
        errors: list[str],
        exc: BaseException,
    ) -> None:
        """Persist FAILED status for an interrupted or crashing ScrapeRun."""
        secrets = self._secrets_to_redact()
        safe_exc = sanitize_error_message(exc, secrets_to_redact=secrets)
        summary = redact_secrets("\n".join([*errors, safe_exc]), secrets)[:4000]
        with suppress(SQLAlchemyError):
            async with self._session_factory() as session:
                scrape_run = await session.get(ScrapeRun, run_id)
                if scrape_run is not None:
                    scrape_run.status = RunStatus.FAILED
                    scrape_run.error_count = max(1, len(errors) + 1)
                    scrape_run.error_summary = summary
                    scrape_run.finished_at = datetime.now(UTC)
                    await session.commit()

    async def send_test_notification(
        self,
        *,
        lead: HotLeadPayload | None = None,
        channel: str | None = None,
    ) -> tuple[HotLeadPayload, bool, list[NotificationResult]]:
        """Dispatch a one-off test alert using an existing lead or synthetic payload."""
        if not self._notifiers:
            raise NotificationChannelUnavailableError(
                "No active notification channels configured. "
                "Set Telegram or Airtable credentials in .env."
            )

        target_notifiers = list(self._notifiers)
        if channel and channel.strip():
            requested = channel.strip().lower()
            target_notifiers = [n for n in target_notifiers if n.channel_name == requested]
            if not target_notifiers:
                active = ", ".join(n.channel_name for n in self._notifiers)
                raise NotificationChannelUnavailableError(
                    f"Notification channel '{channel}' is not active. Active channels: {active}."
                )

        is_synthetic = lead is None
        payload = lead or HotLeadPayload(
            id=0,
            source="demo",
            source_channel="Manual Test",
            external_id="test_notification_0",
            url="https://news.ycombinator.com",
            author="Robomate Test Prospect",
            title="[Test Lead] Seeking AI agent & workflow automation partner",
            published_at=datetime.now(UTC),
            score=9,
            pain_summary=(
                "Synthetic hot lead triggered via POST /api/notifications/test to verify "
                "external alert formatting and delivery."
            ),
            budget_stage_estimate="Test trigger ($10k+ automation project simulation)",
            pitch_draft=(
                "Hi team — saw your request for an autonomous AI workflow. At Robomate, we "
                "deliver production LLM agents and FastAPI/n8n automations. Open to a 15-minute "
                "scoping call this week?"
            ),
            crm_status=CRMStatus.NEW,
        )

        results: list[NotificationResult] = []
        for notifier in target_notifiers:
            results.append(await notifier.send(self._http_client, payload))

        return payload, is_synthetic, results

    async def run(self, *, trigger: RunTrigger = RunTrigger.MANUAL) -> ScrapeRunRead:
        """Execute one full lead-generation pipeline run under an overlap lock."""
        if self._run_lock.locked():
            raise PipelineAlreadyRunningError("A pipeline run is already in progress.")

        async with self._run_lock:
            errors: list[str] = []
            run_id = await self._create_run_record(trigger)

            try:
                now = datetime.now(UTC)
                since = now - timedelta(hours=self._settings.freshness_hours)
                fetched_posts = await self._collect_all(since=since, errors=errors)
                to_qualify = await self._pre_filter_and_budget(
                    run_id=run_id,
                    fetched_posts=fetched_posts,
                    now=now,
                )
                qualification_results = await self._qualify_candidates(to_qualify)
                (
                    hot_leads,
                    qualified_count,
                    hot_leads_count,
                ) = await self._persist_qualification_results(
                    run_id=run_id,
                    results=qualification_results,
                    errors=errors,
                )
                return await self._finalize_run(
                    run_id=run_id,
                    trigger=trigger,
                    hot_leads=hot_leads,
                    qualified_count=qualified_count,
                    hot_leads_count=hot_leads_count,
                    errors=errors,
                )
            except BaseException as exc:
                safe_exc = sanitize_error_message(exc, secrets_to_redact=self._secrets_to_redact())
                logger.exception("Pipeline run #%d failed fatally: %s", run_id, safe_exc)
                await asyncio.shield(self._mark_run_failed(run_id=run_id, errors=errors, exc=exc))
                if isinstance(exc, SQLAlchemyError):
                    raise StorageError("Failed to persist pipeline run state.") from exc
                raise
