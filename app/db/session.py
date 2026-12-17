"""Create and expose database session management for the application."""

from collections.abc import AsyncIterator

from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.db.manager import DatabaseSessionManager

sessionmanager = DatabaseSessionManager(host=settings.database_url)


async def get_session() -> AsyncIterator[AsyncSession]:
    """Yield a database session from the global session manager."""
    async with sessionmanager.session() as session:
        yield session
