"""Database query and CRM mutation service encapsulating all persistence details."""

from __future__ import annotations

from sqlalchemy import Select, and_, case, func, or_, select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import selectinload

from app.core.exceptions import DatabaseUnavailableError, LeadNotFoundError, StorageError
from app.core.logging import get_logger
from app.db.models import CRMStatus, Lead, ProcessingStatus, ScrapeRun
from app.schemas.lead import LeadListResponse, LeadRead
from app.schemas.run import DashboardStats, ScrapeRunRead

logger = get_logger(__name__)


class LeadService:
    """Encapsulate CRM queries, status updates, KPI aggregation, and DB health checks."""

    def __init__(self, *, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    @staticmethod
    def _escape_like(value: str) -> str:
        """Escape SQL LIKE wildcards so user search terms match literally."""
        return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")

    @staticmethod
    def _apply_filters(
        stmt: Select,
        *,
        qualified_only: bool = True,
        min_score: int | None = None,
        crm_status: CRMStatus | None = None,
        source: str | None = None,
        search: str | None = None,
    ) -> Select:
        """Apply shared CRM filtering predicates to a Lead SQLAlchemy statement."""
        if qualified_only:
            stmt = stmt.where(Lead.processing_status == ProcessingStatus.QUALIFIED)
        if min_score is not None:
            stmt = stmt.where(Lead.score.is_not(None), Lead.score >= min_score)
        if crm_status is not None:
            stmt = stmt.where(Lead.crm_status == crm_status)
        if source:
            stmt = stmt.where(Lead.source == source.strip().lower())
        if search and search.strip():
            term = f"%{LeadService._escape_like(search.strip())}%"
            stmt = stmt.where(
                or_(
                    Lead.title.ilike(term, escape="\\"),
                    Lead.body.ilike(term, escape="\\"),
                    Lead.pain_summary.ilike(term, escape="\\"),
                    Lead.author.ilike(term, escape="\\"),
                )
            )
        return stmt

    async def check_database_health(self) -> None:
        """Verify database connectivity or raise DatabaseUnavailableError."""
        try:
            async with self._session_factory() as session:
                await session.execute(text("SELECT 1"))
        except (SQLAlchemyError, OSError) as exc:
            logger.warning("Database health check failed: %s", exc)
            raise DatabaseUnavailableError("Database connection check failed.") from exc

    async def list_leads(
        self,
        *,
        qualified_only: bool = True,
        min_score: int | None = None,
        crm_status: CRMStatus | None = None,
        source: str | None = None,
        search: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> LeadListResponse:
        """Return paginated leads matching CRM filters along with total count."""
        try:
            async with self._session_factory() as session:
                count_stmt = self._apply_filters(
                    select(func.count(Lead.id)),
                    qualified_only=qualified_only,
                    min_score=min_score,
                    crm_status=crm_status,
                    source=source,
                    search=search,
                )
                total = int((await session.execute(count_stmt)).scalar_one())

                items_stmt = (
                    self._apply_filters(
                        select(Lead).options(selectinload(Lead.notifications)),
                        qualified_only=qualified_only,
                        min_score=min_score,
                        crm_status=crm_status,
                        source=source,
                        search=search,
                    )
                    .order_by(
                        Lead.score.desc().nullslast(),
                        Lead.published_at.desc(),
                        Lead.id.desc(),
                    )
                    .limit(limit)
                    .offset(offset)
                )
                items = list((await session.execute(items_stmt)).scalars().all())
                return LeadListResponse(
                    items=[LeadRead.model_validate(item) for item in items],
                    total=total,
                    limit=limit,
                    offset=offset,
                )
        except SQLAlchemyError as exc:
            logger.exception("Failed to list leads: %s", exc)
            raise StorageError("Failed to query leads from database.") from exc

    async def get_lead(self, lead_id: int) -> LeadRead:
        """Fetch a single lead with its notification logs or raise LeadNotFoundError."""
        try:
            async with self._session_factory() as session:
                stmt = (
                    select(Lead).options(selectinload(Lead.notifications)).where(Lead.id == lead_id)
                )
                lead = (await session.execute(stmt)).scalar_one_or_none()
        except SQLAlchemyError as exc:
            logger.exception("Failed to fetch lead %d: %s", lead_id, exc)
            raise StorageError(f"Failed to fetch lead {lead_id}.") from exc

        if lead is None:
            raise LeadNotFoundError(lead_id)
        return LeadRead.model_validate(lead)

    async def update_crm_status(
        self,
        lead_id: int,
        crm_status: CRMStatus,
    ) -> LeadRead:
        """Transition a lead's CRM status or raise LeadNotFoundError."""
        try:
            async with self._session_factory() as session:
                stmt = (
                    select(Lead).options(selectinload(Lead.notifications)).where(Lead.id == lead_id)
                )
                lead = (await session.execute(stmt)).scalar_one_or_none()
                if lead is None:
                    raise LeadNotFoundError(lead_id)

                lead.crm_status = crm_status
                await session.commit()
                await session.refresh(lead)
                return LeadRead.model_validate(lead)
        except LeadNotFoundError:
            raise
        except SQLAlchemyError as exc:
            logger.exception("Failed to update CRM status for lead %d: %s", lead_id, exc)
            raise StorageError(f"Failed to update lead {lead_id}.") from exc

    async def list_runs(self, *, limit: int = 20) -> list[ScrapeRunRead]:
        """Return the most recent pipeline executions."""
        try:
            async with self._session_factory() as session:
                stmt = (
                    select(ScrapeRun)
                    .order_by(ScrapeRun.started_at.desc(), ScrapeRun.id.desc())
                    .limit(limit)
                )
                runs = list((await session.execute(stmt)).scalars().all())
                return [ScrapeRunRead.model_validate(run) for run in runs]
        except SQLAlchemyError as exc:
            logger.exception("Failed to list scrape runs: %s", exc)
            raise StorageError("Failed to query scrape runs.") from exc

    async def get_dashboard_stats(self, *, hot_threshold: int = 7) -> DashboardStats:
        """Compute KPI aggregates and fetch the latest scrape run."""
        try:
            async with self._session_factory() as session:
                counts_row = (
                    await session.execute(
                        select(
                            func.count(Lead.id),
                            func.coalesce(
                                func.sum(
                                    case(
                                        (Lead.processing_status == ProcessingStatus.QUALIFIED, 1),
                                        else_=0,
                                    )
                                ),
                                0,
                            ),
                            func.coalesce(
                                func.sum(
                                    case(
                                        (
                                            Lead.processing_status == ProcessingStatus.FILTERED_OUT,
                                            1,
                                        ),
                                        else_=0,
                                    )
                                ),
                                0,
                            ),
                            func.coalesce(
                                func.sum(
                                    case(
                                        (
                                            and_(
                                                Lead.processing_status
                                                == ProcessingStatus.QUALIFIED,
                                                Lead.score.is_not(None),
                                                Lead.score >= hot_threshold,
                                            ),
                                            1,
                                        ),
                                        else_=0,
                                    )
                                ),
                                0,
                            ),
                        )
                    )
                ).one()
                total_posts_seen = int(counts_row[0] or 0)
                qualified_leads = int(counts_row[1] or 0)
                filtered_out_posts = int(counts_row[2] or 0)
                hot_leads = int(counts_row[3] or 0)

                crm_rows = (
                    await session.execute(
                        select(Lead.crm_status, func.count(Lead.id))
                        .where(Lead.processing_status == ProcessingStatus.QUALIFIED)
                        .group_by(Lead.crm_status)
                    )
                ).all()
                by_crm_status: dict[str, int] = {status.value: 0 for status in CRMStatus}
                for crm_status, count in crm_rows:
                    key = crm_status.value if isinstance(crm_status, CRMStatus) else str(crm_status)
                    by_crm_status[key] = int(count)

                source_rows = (
                    await session.execute(
                        select(Lead.source, func.count(Lead.id))
                        .where(Lead.processing_status == ProcessingStatus.QUALIFIED)
                        .group_by(Lead.source)
                    )
                ).all()
                by_source = {str(source): int(count) for source, count in source_rows}

                last_run_row = (
                    await session.execute(
                        select(ScrapeRun)
                        .order_by(ScrapeRun.started_at.desc(), ScrapeRun.id.desc())
                        .limit(1)
                    )
                ).scalar_one_or_none()
                last_run = ScrapeRunRead.model_validate(last_run_row) if last_run_row else None

                return DashboardStats(
                    total_posts_seen=total_posts_seen,
                    qualified_leads=qualified_leads,
                    filtered_out_posts=filtered_out_posts,
                    hot_leads=hot_leads,
                    by_crm_status=by_crm_status,
                    by_source=by_source,
                    last_run=last_run,
                )
        except SQLAlchemyError as exc:
            logger.exception("Failed to aggregate dashboard stats: %s", exc)
            raise StorageError("Failed to compute dashboard statistics.") from exc
