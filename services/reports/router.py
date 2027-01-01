from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_session
from services.reports.schemas import ReportAccepted, ReportResponse
from services.reports.service import ReportService

router = APIRouter()


async def get_report_service(session: Annotated[AsyncSession, Depends(get_session)]) -> ReportService:
    return ReportService(session)


@router.post("/reports", status_code=status.HTTP_202_ACCEPTED)
async def create_report(
    response: Response, service: Annotated[ReportService, Depends(get_report_service)]
) -> ReportAccepted:
    report = await service.create_report()
    response.headers["Location"] = f"/reports/{report.id}"
    return report


@router.get("/reports/{report_id}")
async def get_report(report_id: UUID, service: Annotated[ReportService, Depends(get_report_service)]) -> ReportResponse:
    return await service.get_report(report_id)
