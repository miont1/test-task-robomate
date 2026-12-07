"""APScheduler background job manager for autonomous periodic pipeline execution."""

from __future__ import annotations

from datetime import UTC

from apscheduler.schedulers.asyncio import AsyncIOScheduler

from app.core.exceptions import PipelineAlreadyRunningError
from app.core.logging import get_logger
from app.db.models import RunTrigger
from app.services.pipeline import PipelineService

logger = get_logger(__name__)

_JOB_ID = "leadgen_scrape_job"


class SchedulerManager:
    """Manage the AsyncIOScheduler lifecycle for periodic lead generation runs."""

    def __init__(
        self,
        *,
        pipeline: PipelineService,
        interval_minutes: int = 30,
    ) -> None:
        self._pipeline = pipeline
        self._interval_minutes = interval_minutes
        self._scheduler = AsyncIOScheduler(timezone=UTC)

    @property
    def is_running(self) -> bool:
        """Return True when the underlying APScheduler loop is active."""
        return bool(self._scheduler.running)

    async def _run_scheduled_scrape(self) -> None:
        """Invoke the pipeline on schedule while gracefully skipping overlapping ticks."""
        try:
            await self._pipeline.run(trigger=RunTrigger.SCHEDULED)
        except PipelineAlreadyRunningError:
            logger.info("Skipping scheduled scrape tick because a run is already active.")
        except Exception as exc:
            logger.exception("Scheduled pipeline tick failed: %s", exc)

    def start(self) -> None:
        """Register the interval job and start the scheduler."""
        if self._scheduler.running:
            return
        self._scheduler.add_job(
            self._run_scheduled_scrape,
            trigger="interval",
            minutes=self._interval_minutes,
            id=_JOB_ID,
            max_instances=1,
            coalesce=True,
            misfire_grace_time=300,
            replace_existing=True,
        )
        self._scheduler.start()
        logger.info(
            "APScheduler started: running lead pipeline every %d minutes.",
            self._interval_minutes,
        )

    def shutdown(self) -> None:
        """Stop the scheduler cleanly if currently running."""
        if self._scheduler.running:
            self._scheduler.shutdown(wait=False)
            logger.info("APScheduler stopped.")
