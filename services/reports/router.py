import logging
from datetime import datetime, timezone
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession
from taskiq.exceptions import SendTaskError

from app.db.session import get_session
from db_models import Report, ReportStatus
from services.reports.schemas import ReportAccepted, ReportResponse
from services.reports.tasks import generate_report

router = APIRouter()
logger = logging.getLogger(__name__)


@router.post("/reports", status_code=status.HTTP_202_ACCEPTED)
async def create_report(response: Response, session: AsyncSession = Depends(get_session)) -> ReportAccepted:
    report = Report(status=ReportStatus.PENDING, created_at=datetime.now(timezone.utc))
    session.add(report)
    await session.flush()
    report_id = report.id
    await session.commit()

    try:
        await generate_report.kiq(str(report_id))
    except SendTaskError as exc:
        logger.exception("Report %s could not be enqueued", report_id)
        await session.execute(
            update(Report)
            .where(Report.id == report_id, Report.status == ReportStatus.PENDING)
            .values(
                status=ReportStatus.FAILED,
                finished_at=datetime.now(timezone.utc),
                error="Report could not be enqueued",
            )
        )
        await session.commit()
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Report queue unavailable") from exc

    response.headers["Location"] = f"/reports/{report_id}"
    return ReportAccepted(id=report_id, status=ReportStatus.PENDING)


@router.get("/reports/{report_id}")
async def get_report(report_id: UUID, session: AsyncSession = Depends(get_session)) -> ReportResponse:
    report = await session.get(Report, report_id)
    if report is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Report not found")

    return ReportResponse.model_validate(report)
