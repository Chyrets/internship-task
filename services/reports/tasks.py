import logging
from datetime import datetime, timezone
from uuid import UUID

from sqlalchemy import select, update
from taskiq import TaskiqEvents, TaskiqState
from taskiq_redis import RedisStreamBroker

from app.config import settings
from app.db.session import sessionmanager
from db_models import Report, ReportStatus
from services.reports.queries import weekly_report

logger = logging.getLogger(__name__)
broker = RedisStreamBroker(
    settings.redis_url,
    queue_name="report-jobs",
    consumer_id="0",
    unacknowledged_lock_timeout=30,
    socket_connect_timeout=5,
    socket_timeout=5,
)


@broker.on_event(TaskiqEvents.WORKER_STARTUP)
async def init_db(state: TaskiqState) -> None:
    sessionmanager.init()


@broker.on_event(TaskiqEvents.WORKER_SHUTDOWN)
async def close_db(state: TaskiqState) -> None:
    await sessionmanager.close()


@broker.task
async def generate_report(report_id: str) -> None:
    report_uuid = UUID(report_id)
    try:
        async with sessionmanager.session() as session:
            await session.execute(
                update(Report)
                .where(Report.id == report_uuid, Report.status == ReportStatus.PENDING)
                .values(status=ReportStatus.RUNNING)
            )
            await session.commit()

            # RUNNING jobs can be resumed after a worker dies. The row lock serializes redelivery.
            report = await session.scalar(select(Report).where(Report.id == report_uuid).with_for_update())
            if report is None or report.status != ReportStatus.RUNNING:
                return

            weeks = await weekly_report(session)
            report.result = [week.model_dump(mode="json") for week in weeks]
            report.status = ReportStatus.SUCCESS
            report.finished_at = datetime.now(timezone.utc)
            await session.commit()
    except Exception:
        logger.exception("Report %s could not be generated", report_id)
        async with sessionmanager.session() as session:
            await session.execute(
                update(Report)
                .where(Report.id == report_uuid, Report.status.in_([ReportStatus.PENDING, ReportStatus.RUNNING]))
                .values(
                    status=ReportStatus.FAILED,
                    finished_at=datetime.now(timezone.utc),
                    error="Report generation failed",
                )
            )
            await session.commit()
        raise
