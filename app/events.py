from sqlalchemy.ext.asyncio import AsyncSession

from libs.contracts import EventEnvelope, EventType
from services.ledger.events import create_wallets


async def dispatch_event(event: EventEnvelope, session: AsyncSession) -> None:
    event_type = EventType(event.event_type)
    if event_type == EventType.USER_REGISTERED:
        await create_wallets(event, session)
