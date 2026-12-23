import datetime
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from db_models import IdempotencyKey, Transaction, TransactionStatus, User, UserStatus
from exceptions import (
    BadRequestDataException,
    CreateTransactionForBlockedUserException,
    NegativeBalanceException,
    TransactionAlreadyRollbackedException,
    TransactionDoesNotBelongToUserException,
    TransactionNotExistsException,
    UpdateTransactionForBlockedUserException,
    UserNotExistsException,
)
from python_models import CurrencyEnum, RequestTransactionModel, TransactionModel, TransactionStatusEnum
from services.ledger.dao import LedgerDAO


@dataclass(frozen=True)
class TransactionResult:
    status_code: int
    body: dict[str, Any]


def transaction_response(entry: Transaction) -> TransactionModel:
    return TransactionModel(
        id=entry.id,
        user_id=entry.user_id,
        currency=CurrencyEnum(entry.currency),
        amount=entry.amount,
        status=TransactionStatusEnum(entry.status),
        created=entry.created_at,
    )


class LedgerService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.dao = LedgerDAO(session)

    async def list_transactions(self, user_id: int | None, limit: int, offset: int) -> list[TransactionModel]:
        entries = await self.dao.list_transactions(user_id, limit, offset)
        return [transaction_response(entry) for entry in entries]

    async def create_transaction(
        self, user_id: int, transaction: RequestTransactionModel, key: str, request_hash: str
    ) -> TransactionResult:
        operation = "create_transaction"
        async with self.session.begin():
            user = await self._lock_user(user_id)
            replay = await self._replay(user_id, key, operation, request_hash)
            if replay is not None:
                return replay

            if transaction.amount == 0:
                raise BadRequestDataException(
                    status.HTTP_422_UNPROCESSABLE_ENTITY, "Transaction can not have zero amount"
                )
            if user.status == UserStatus.BLOCKED:
                raise CreateTransactionForBlockedUserException(
                    status.HTTP_403_FORBIDDEN, f"User with id=`{user_id}` is blocked"
                )

            await self._apply_balance_delta(user_id, transaction.currency.value, transaction.amount)
            entry = Transaction(
                user_id=user_id,
                currency=transaction.currency.value,
                amount=transaction.amount,
                status=TransactionStatus.PROCESSED,
                created_at=datetime.datetime.now(datetime.timezone.utc),
            )
            await self.dao.add_transaction(entry)
            return self._store_result(entry, key, operation, request_hash, status.HTTP_201_CREATED)

    async def rollback_transaction(
        self, user_id: int, transaction_id: int, key: str, request_hash: str
    ) -> TransactionResult:
        operation = "rollback_transaction"
        async with self.session.begin():
            user = await self._lock_user(user_id)
            replay = await self._replay(user_id, key, operation, request_hash)
            if replay is not None:
                return replay

            entry = await self.dao.get_transaction(transaction_id)
            if entry is None:
                raise TransactionNotExistsException(
                    status.HTTP_404_NOT_FOUND, f"Transaction with id=`{transaction_id}` does not exist"
                )
            if entry.user_id != user_id:
                raise TransactionDoesNotBelongToUserException(
                    status.HTTP_400_BAD_REQUEST,
                    f"Transaction with id=`{transaction_id}` does not belong to user with id=`{user_id}`",
                )
            if user.status == UserStatus.BLOCKED:
                raise UpdateTransactionForBlockedUserException(
                    status.HTTP_403_FORBIDDEN, f"User with id=`{user_id}` is blocked"
                )

            updated_entry = await self.dao.mark_rolled_back(transaction_id)
            if updated_entry is None:
                raise TransactionAlreadyRollbackedException(
                    status.HTTP_400_BAD_REQUEST, f"Transaction with id=`{transaction_id}` is already rolled back"
                )
            await self._apply_balance_delta(user_id, updated_entry.currency, -updated_entry.amount)
            return self._store_result(updated_entry, key, operation, request_hash, status.HTTP_200_OK)

    async def _lock_user(self, user_id: int) -> User:
        # Lock before checking for a replay to serialize ledger writes and status changes for this user.
        user = await self.dao.lock_user(user_id)
        if user is None:
            raise UserNotExistsException(status.HTTP_404_NOT_FOUND, f"User with id=`{user_id}` does not exist")
        return user

    async def _replay(self, user_id: int, key: str, operation: str, request_hash: str) -> TransactionResult | None:
        saved = await self.dao.get_idempotency_key(user_id, key, operation)
        if saved is None:
            return None
        if saved.request_hash != request_hash:
            raise HTTPException(status.HTTP_409_CONFLICT, "Idempotency-Key was already used with a different request")
        return TransactionResult(saved.response_status, saved.response_body)

    async def _apply_balance_delta(self, user_id: int, currency: str, amount: Decimal) -> None:
        if await self.dao.update_balance(user_id, currency, amount) is None:
            raise NegativeBalanceException(status.HTTP_400_BAD_REQUEST, "Negative balance")

    def _store_result(
        self, entry: Transaction, key: str, operation: str, request_hash: str, response_status: int
    ) -> TransactionResult:
        body = transaction_response(entry).model_dump(mode="json")
        self.dao.add_idempotency_key(
            IdempotencyKey(
                user_id=entry.user_id,
                key=key,
                operation=operation,
                request_hash=request_hash,
                response_status=response_status,
                response_body=body,
                created_at=datetime.datetime.now(datetime.timezone.utc),
            )
        )
        return TransactionResult(response_status, body)
