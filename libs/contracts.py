from datetime import datetime
from enum import StrEnum
from typing import Any
from uuid import UUID

from pydantic import BaseModel


class EventType(StrEnum):
    USER_REGISTERED = "user.registered"
    USER_BLOCKED = "user.blocked"
    USER_UNBLOCKED = "user.unblocked"
    TRANSACTION_PROCESSED = "transaction.processed"
    TRANSACTION_ROLLED_BACK = "transaction.rolled_back"


class EventEnvelope(BaseModel):
    event_id: UUID
    event_type: str
    occurred_at: datetime
    correlation_id: UUID
    producer: str
    payload: dict[str, Any]
