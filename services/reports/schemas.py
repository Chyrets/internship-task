from datetime import date, datetime
from decimal import Decimal
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from db_models import ReportStatus


class ReportAccepted(BaseModel):
    id: UUID
    status: ReportStatus


class ReportWeek(BaseModel):
    start_date: date
    end_date: date
    registered_users_count: int
    deposit_users_count: int
    not_rollbacked_deposit_amount: Decimal
    not_rollbacked_withdraw_amount: Decimal
    transactions_count: int
    not_rollbacked_transactions_count: int


class ReportResponse(ReportAccepted):
    model_config = ConfigDict(from_attributes=True)

    created_at: datetime
    finished_at: datetime | None
    result: list[ReportWeek] | None
    error: str | None
