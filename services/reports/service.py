import logging
from datetime import datetime, timezone
from uuid import UUID

from fastapi import HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession
from taskiq.exceptions import SendTaskError

from db_models import Report, ReportStatus
from services.reports.dao import ReportDAO
from services.reports.schemas import ReportAccepted, ReportResponse
from services.reports.tasks import generate_report

logger = logging.getLogger(__name__)


class ReportService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.dao = ReportDAO(session)

    async def create_report(self) -> ReportAccepted:
        async with self.session.begin():
            report = Report(status=ReportStatus.PENDING, created_at=datetime.now(timezone.utc))
            await self.dao.add(report)
            report_id = report.id

        try:
            await generate_report.kiq(str(report_id))
        except SendTaskError as exc:
            logger.exception("Report %s could not be enqueued", report_id)
            async with self.session.begin():
                await self.dao.mark_failed(report_id, "Report could not be enqueued", (ReportStatus.PENDING,))
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Report queue unavailable"
            ) from exc

        return ReportAccepted(id=report_id, status=ReportStatus.PENDING)

    async def get_report(self, report_id: UUID) -> ReportResponse:
        report = await self.dao.get(report_id)
        if report is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Report not found")

        return ReportResponse.model_validate(report)
