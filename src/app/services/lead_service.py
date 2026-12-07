"""Database query and CRM mutation service for leads, stats, and run history."""

from __future__ import annotations

from sqlalchemy import Select, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.db.models import CRMStatus, Lead, ProcessingStatus, ScrapeRun
from app.schemas.run import DashboardStats, ScrapeRunRead


class LeadService:
    """Encapsulate CRM read/filter queries, status updates, and KPI aggregation."""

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
            term = f"%{search.strip()}%"
            stmt = stmt.where(
                or_(
                    Lead.title.ilike(term),
                    Lead.body.ilike(term),
                    Lead.pain_summary.ilike(term),
                    Lead.author.ilike(term),
                )
            )
        return stmt

    async def list_leads(
        self,
        session: AsyncSession,
        *,
        qualified_only: bool = True,
        min_score: int | None = None,
        crm_status: CRMStatus | None = None,
        source: str | None = None,
        search: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[Lead], int]:
        """Return paginated leads matching CRM filters along with total count."""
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
            .order_by(Lead.score.desc().nullslast(), Lead.published_at.desc(), Lead.id.desc())
            .limit(limit)
            .offset(offset)
        )
        items = list((await session.execute(items_stmt)).scalars().all())
        return items, total

    async def get_lead(self, session: AsyncSession, lead_id: int) -> Lead | None:
        """Fetch a single lead with its notification logs."""
        stmt = select(Lead).options(selectinload(Lead.notifications)).where(Lead.id == lead_id)
        return (await session.execute(stmt)).scalar_one_or_none()

    async def update_crm_status(
        self,
        session: AsyncSession,
        lead_id: int,
        crm_status: CRMStatus,
    ) -> Lead | None:
        """Transition a lead's CRM status and return the updated lead."""
        lead = await self.get_lead(session, lead_id)
        if lead is None:
            return None

        lead.crm_status = crm_status
        await session.commit()
        return await self.get_lead(session, lead_id)

    async def list_runs(
        self,
        session: AsyncSession,
        *,
        limit: int = 20,
    ) -> list[ScrapeRun]:
        """Return the most recent pipeline executions."""
        stmt = (
            select(ScrapeRun)
            .order_by(ScrapeRun.started_at.desc(), ScrapeRun.id.desc())
            .limit(limit)
        )
        return list((await session.execute(stmt)).scalars().all())

    async def get_dashboard_stats(
        self,
        session: AsyncSession,
        *,
        hot_threshold: int = 7,
    ) -> DashboardStats:
        """Compute KPI aggregates and fetch the latest scrape run."""
        total_posts_seen = int((await session.execute(select(func.count(Lead.id)))).scalar_one())
        qualified_leads = int(
            (
                await session.execute(
                    select(func.count(Lead.id)).where(
                        Lead.processing_status == ProcessingStatus.QUALIFIED
                    )
                )
            ).scalar_one()
        )
        filtered_out_posts = int(
            (
                await session.execute(
                    select(func.count(Lead.id)).where(
                        Lead.processing_status == ProcessingStatus.FILTERED_OUT
                    )
                )
            ).scalar_one()
        )
        hot_leads = int(
            (
                await session.execute(
                    select(func.count(Lead.id)).where(
                        Lead.processing_status == ProcessingStatus.QUALIFIED,
                        Lead.score.is_not(None),
                        Lead.score >= hot_threshold,
                    )
                )
            ).scalar_one()
        )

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

        recent_runs = await self.list_runs(session, limit=1)
        last_run = ScrapeRunRead.model_validate(recent_runs[0]) if recent_runs else None

        return DashboardStats(
            total_posts_seen=total_posts_seen,
            qualified_leads=qualified_leads,
            filtered_out_posts=filtered_out_posts,
            hot_leads=hot_leads,
            by_crm_status=by_crm_status,
            by_source=by_source,
            last_run=last_run,
        )
