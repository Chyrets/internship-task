from datetime import datetime, timezone
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from db_models import Report, ReportStatus


class ReportDAO:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def add(self, report: Report) -> None:
        self.session.add(report)
        await self.session.flush()

    async def get(self, report_id: UUID) -> Report | None:
        return await self.session.get(Report, report_id)

    async def mark_running(self, report_id: UUID) -> None:
        await self.session.execute(
            update(Report)
            .where(Report.id == report_id, Report.status == ReportStatus.PENDING)
            .values(status=ReportStatus.RUNNING)
        )

    async def lock(self, report_id: UUID) -> Report | None:
        return await self.session.scalar(select(Report).where(Report.id == report_id).with_for_update())

    async def mark_failed(self, report_id: UUID, error: str, expected_statuses: tuple[ReportStatus, ...]) -> None:
        await self.session.execute(
            update(Report)
            .where(Report.id == report_id, Report.status.in_(expected_statuses))
            .values(status=ReportStatus.FAILED, finished_at=datetime.now(timezone.utc), error=error)
        )
