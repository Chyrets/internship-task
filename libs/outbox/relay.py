import logging
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta, timezone
from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from db_models import DeadLetter, OutboxEvent, OutboxStatus
from libs.contracts import EventEnvelope

logger = logging.getLogger(__name__)
MAX_ATTEMPTS = 5

EventHandler = Callable[[EventEnvelope, AsyncSession], Awaitable[None]]


async def publish_next(session: AsyncSession, handler: EventHandler) -> bool:
    return await _publish(session, handler) is not None


async def publish_new_event(session: AsyncSession, event_id: UUID, handler: EventHandler) -> OutboxStatus | None:
    return await _publish(session, handler, event_id)


async def _publish(session: AsyncSession, handler: EventHandler, event_id: UUID | None = None) -> OutboxStatus | None:
    async with session.begin():
        if session.get_bind().dialect.name == "sqlite":
            # Start a write transaction before the savepoint because SQLite has no row locks.
            await session.execute(text("BEGIN IMMEDIATE"))

        query = select(OutboxEvent).execution_options(populate_existing=True)
        if event_id is None:
            query = (
                query.where(
                    OutboxEvent.status == OutboxStatus.PENDING,
                    OutboxEvent.next_attempt_at <= datetime.now(timezone.utc),
                )
                .order_by(OutboxEvent.next_attempt_at, OutboxEvent.created_at, OutboxEvent.id)
                .limit(1)
                .with_for_update(skip_locked=True)
            )
        else:
            query = query.where(OutboxEvent.id == event_id).with_for_update()

        row = await session.scalar(query)
        if row is None:
            return None
        if row.status != OutboxStatus.PENDING or (event_id is not None and row.attempts):
            return row.status

        occurred_at = row.created_at
        if occurred_at.tzinfo is None:
            occurred_at = occurred_at.replace(tzinfo=timezone.utc)
        event = EventEnvelope(
            event_id=row.id,
            event_type=row.event_type,
            occurred_at=occurred_at,
            correlation_id=row.correlation_id,
            producer=row.producer,
            payload=row.payload,
        )
        try:
            async with session.begin_nested():
                await handler(event, session)
        except Exception as exc:
            row.attempts += 1
            row.last_error = f"{type(exc).__name__}: {exc}".replace("\x00", "\\0")
            failed_at = datetime.now(timezone.utc)
            if row.attempts == MAX_ATTEMPTS:
                row.status = OutboxStatus.DEAD
                session.add(
                    DeadLetter(
                        source_event_id=row.id,
                        attempts=row.attempts,
                        error=row.last_error,
                        failed_at=failed_at,
                        envelope=event.model_dump(mode="json"),
                    )
                )
            else:
                row.next_attempt_at = failed_at + timedelta(seconds=2 ** (row.attempts - 1))
            logger.exception("Outbox event %s failed on attempt %d", row.id, row.attempts)
        else:
            row.status = OutboxStatus.PUBLISHED
            row.published_at = datetime.now(timezone.utc)

        return row.status
