from datetime import datetime, timezone

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from db_models import InboxEvent, UserBalance
from libs.contracts import EventEnvelope
from python_models import CurrencyEnum


async def create_wallets(event: EventEnvelope, session: AsyncSession) -> None:
    claimed = await session.scalar(
        insert(InboxEvent)
        .values(event_id=event.event_id, processed_at=datetime.now(timezone.utc))
        .on_conflict_do_nothing(index_elements=[InboxEvent.event_id])
        .returning(InboxEvent.event_id)
    )
    if claimed is None:
        return

    user_id = event.payload["user_id"]
    await session.execute(
        insert(UserBalance)
        .values([{"user_id": user_id, "currency": currency.value, "amount": 0} for currency in CurrencyEnum])
        .on_conflict_do_nothing(index_elements=[UserBalance.user_id, UserBalance.currency])
    )
