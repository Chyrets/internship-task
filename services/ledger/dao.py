from collections.abc import Sequence
from decimal import Decimal

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from db_models import IdempotencyKey, Transaction, TransactionStatus, User, UserBalance


class LedgerDAO:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def lock_user(self, user_id: int) -> User | None:
        return await self.session.scalar(select(User).where(User.id == user_id).with_for_update())

    async def get_idempotency_key(self, user_id: int, key: str, operation: str) -> IdempotencyKey | None:
        return await self.session.scalar(
            select(IdempotencyKey).where(
                IdempotencyKey.user_id == user_id,
                IdempotencyKey.key == key,
                IdempotencyKey.operation == operation,
            )
        )

    async def update_balance(self, user_id: int, currency: str, delta: Decimal) -> Decimal | None:
        new_amount = UserBalance.amount + delta
        return await self.session.scalar(
            update(UserBalance)
            .where(UserBalance.user_id == user_id, UserBalance.currency == currency, new_amount >= 0)
            .values(amount=new_amount)
            .returning(UserBalance.amount)
        )

    async def list_transactions(self, user_id: int | None, limit: int, offset: int) -> Sequence[Transaction]:
        query = select(Transaction).order_by(Transaction.created_at.desc(), Transaction.id.desc())
        if user_id is not None:
            query = query.where(Transaction.user_id == user_id)
        return (await self.session.scalars(query.limit(limit).offset(offset))).all()

    async def get_transaction(self, transaction_id: int) -> Transaction | None:
        return await self.session.get(Transaction, transaction_id)

    async def add_transaction(self, entry: Transaction) -> None:
        self.session.add(entry)
        await self.session.flush()

    async def mark_rolled_back(self, transaction_id: int) -> Transaction | None:
        return await self.session.scalar(
            update(Transaction)
            .where(Transaction.id == transaction_id, Transaction.status == TransactionStatus.PROCESSED)
            .values(status=TransactionStatus.ROLLBACKED)
            .returning(Transaction)
            .execution_options(populate_existing=True)
        )

    def add_idempotency_key(self, entry: IdempotencyKey) -> None:
        self.session.add(entry)
