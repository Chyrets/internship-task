import contextlib
from collections.abc import AsyncIterator
from typing import Optional

from sqlalchemy.ext.asyncio import (
    AsyncConnection,
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool

from app.db.exceptions import DatabaseConnectionError, DatabaseNotInitializedError
from db_models import Base


class DatabaseSessionManager:
    """
    Manages asynchronous database connections and sessions using SQLAlchemy.

    This class provides a centralized way to initialize and interact with
    the database engine and sessions.
    """

    def __init__(self, host: str) -> None:
        """
        Initialize the DatabaseSessionManager.

        Args:
            host: The database connection string (e.g., "postgresql+asyncpg://...").
        """
        self._host: str = host
        self._engine: Optional[AsyncEngine] = None
        self._sessionmaker: Optional[async_sessionmaker[AsyncSession]] = None

    @property
    def is_initialized(self) -> bool:
        """
        Check if the database manager has been initialized.

        Returns:
            True if both the engine and sessionmaker are initialized, False otherwise.
        """
        return self._engine is not None and self._sessionmaker is not None

    def init(self) -> None:
        """
        Initialize the database engine and sessionmaker.

        This method must be called before any database operations can be performed.
        It creates an asynchronous engine and an asynchronous session factory.
        """
        if self._engine is None:
            self._engine = create_async_engine(self._host, poolclass=NullPool)
        if self._sessionmaker is None:
            self._sessionmaker = async_sessionmaker(bind=self._engine, autocommit=False, expire_on_commit=False)

    async def close(self) -> None:
        """
        Dispose of the database engine.

        This should be called when the application is shutting down to release
        database resources.

        Raises:
            DatabaseNotInitializedError: If the engine has not been initialized.
        """
        if self._engine is None:
            raise DatabaseNotInitializedError("DatabaseSessionManager engine is not initialized.")
        await self._engine.dispose()
        self._engine = None
        self._sessionmaker = None

    @contextlib.asynccontextmanager
    async def connect(self) -> AsyncIterator[AsyncConnection]:
        """
        Provide an asynchronous database connection.

        This is a context manager that yields an AsyncConnection.
        It handles potential connection errors and ensures rollback on exceptions.

        Yields:
            AsyncConnection: An active asynchronous database connection.

        Raises:
            DatabaseNotInitializedError: If the engine has not been initialized.
            DatabaseConnectionError: If an error occurs while connecting or during
                                     operations within the connection context.
        """
        if self._engine is None:
            raise DatabaseNotInitializedError("DatabaseSessionManager engine is not initialized for connect.")

        async with self._engine.connect() as connection:
            try:
                yield connection
            except Exception as e:
                await connection.rollback()
                raise DatabaseConnectionError(f"Error during database connection context: {e}") from e

    @contextlib.asynccontextmanager
    async def session(self) -> AsyncIterator[AsyncSession]:
        """
        Provide an asynchronous database session.

        This is a context manager that yields an AsyncSession.
        It handles potential session errors, ensures rollback on exceptions,
        and closes the session upon exiting the context.

        Yields:
            AsyncSession: An active asynchronous database session.

        Raises:
            DatabaseNotInitializedError: If the sessionmaker has not been initialized.
            DatabaseSessionError: If an error occurs during session operations,
                                  though typically the original SQLAlchemy or
                                  database driver exception is re-raised after rollback
        """
        if self._sessionmaker is None:
            raise DatabaseNotInitializedError("DatabaseSessionManager sessionmaker is not initialized for session.")

        session: AsyncSession = self._sessionmaker()
        try:
            yield session
        except Exception:
            await session.rollback()
            raise
        finally:
            await session.close()

    @staticmethod
    async def create_all(connection: AsyncConnection) -> None:
        """
        Create all database tables defined in Base.metadata.

        Args:
            connection: An active AsyncConnection to use for the DDL operation.

        Raises:
            DatabaseConnectionError: If an error occurs during table creation.
        """
        try:
            await connection.run_sync(Base.metadata.create_all)
        except Exception as e:
            raise DatabaseConnectionError(f"Error creating database tables: {e}") from e

    @staticmethod
    async def drop_all(connection: AsyncConnection) -> None:
        """
        Drop all database tables defined in Base.metadata.

        Args:
            connection: An active AsyncConnection to use for the DDL operation.

        Raises:
            DatabaseConnectionError: If an error occurs during table dropping.
        """
        try:
            await connection.run_sync(Base.metadata.drop_all)
        except Exception as e:
            raise DatabaseConnectionError(f"Error dropping database tables: {e}") from e
