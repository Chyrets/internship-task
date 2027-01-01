from datetime import datetime, timezone
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from db_models import OutboxEvent
from libs.contracts import EventType


def append_event(
    session: AsyncSession,
    event_type: EventType,
    *,
    aggregate_type: str,
    aggregate_id: int,
    producer: str,
    payload: dict[str, Any],
    occurred_at: datetime | None = None,
) -> UUID:
    event_id = uuid4()
    created_at = occurred_at or datetime.now(timezone.utc)
    session.add(
        OutboxEvent(
            id=event_id,
            aggregate_type=aggregate_type,
            aggregate_id=aggregate_id,
            event_type=event_type,
            correlation_id=event_id,
            producer=producer,
            payload=payload,
            created_at=created_at,
            next_attempt_at=created_at,
        )
    )
    return event_id
