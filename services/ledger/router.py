import datetime
import typing
from decimal import Decimal
from hashlib import sha256

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, status
from fastapi.responses import JSONResponse
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_session
from db_models import IdempotencyKey, Transaction, TransactionStatus, User, UserBalance, UserStatus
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

router = APIRouter()


IdempotencyHeader = typing.Annotated[str | None, Header(alias="Idempotency-Key")]


async def request_fingerprint(request: Request, key: str | None) -> tuple[str, str]:
    if not key or not key.strip():
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Idempotency-Key is required")
    prefix = f"{request.method}\n{request.url.path}\n".encode()
    return key, sha256(prefix + await request.body()).hexdigest()


async def lock_user(session: AsyncSession, user_id: int) -> User:
    # Serialize ledger writes and status changes for this user before checking for a replay.
    user = await session.scalar(select(User).where(User.id == user_id).with_for_update())
    if user is None:
        raise UserNotExistsException(status.HTTP_404_NOT_FOUND, f"User with id=`{user_id}` does not exist")
    return user


async def replay_response(
    session: AsyncSession, user_id: int, key: str, operation: str, request_hash: str
) -> JSONResponse | None:
    saved = await session.scalar(
        select(IdempotencyKey).where(
            IdempotencyKey.user_id == user_id,
            IdempotencyKey.key == key,
            IdempotencyKey.operation == operation,
        )
    )
    if saved is None:
        return None
    if saved.request_hash != request_hash:
        raise HTTPException(status.HTTP_409_CONFLICT, "Idempotency-Key was already used with a different request")
    return JSONResponse(content=saved.response_body, status_code=saved.response_status)


async def apply_balance_delta(session: AsyncSession, user_id: int, currency: str, delta: Decimal) -> None:
    new_amount = UserBalance.amount + delta
    updated_amount = await session.scalar(
        update(UserBalance)
        .where(UserBalance.user_id == user_id, UserBalance.currency == currency, new_amount >= 0)
        .values(amount=new_amount)
        .returning(UserBalance.amount)
    )
    if updated_amount is None:
        raise NegativeBalanceException(status_code=status.HTTP_400_BAD_REQUEST, detail="Negative balance")


def transaction_response(entry: Transaction) -> TransactionModel:
    return TransactionModel(
        id=entry.id,
        user_id=entry.user_id,
        currency=CurrencyEnum(entry.currency),
        amount=entry.amount,
        status=TransactionStatusEnum(entry.status),
        created=entry.created_at,
    )


async def commit_transaction_response(
    session: AsyncSession,
    entry: Transaction,
    key: str,
    operation: str,
    request_hash: str,
    response_status: int,
) -> TransactionModel:
    response = transaction_response(entry)
    session.add(
        IdempotencyKey(
            user_id=entry.user_id,
            key=key,
            operation=operation,
            request_hash=request_hash,
            response_status=response_status,
            response_body=response.model_dump(mode="json"),
            created_at=datetime.datetime.now(datetime.timezone.utc),
        )
    )
    await session.commit()
    return response


@router.get("/transactions", response_model=list[TransactionModel])
async def get_transactions(
    user_id: int | None = None,
    limit: typing.Annotated[int, Query(ge=1)] = 100,
    offset: typing.Annotated[int, Query(ge=0)] = 0,
    session: AsyncSession = Depends(get_session),
) -> list[TransactionModel]:
    query = select(Transaction).order_by(Transaction.created_at.desc(), Transaction.id.desc())
    if user_id is not None:
        query = query.where(Transaction.user_id == user_id)
    transactions = await session.scalars(query.limit(limit).offset(offset))
    return [transaction_response(entry) for entry in transactions]


@router.post(
    "/users/{user_id}/transactions",
    response_model=TransactionModel,
    status_code=status.HTTP_201_CREATED,
)
async def post_transaction(
    user_id: int,
    transaction: RequestTransactionModel,
    request: Request,
    session: AsyncSession = Depends(get_session),
    idempotency_key: IdempotencyHeader = None,
):
    key, request_hash = await request_fingerprint(request, idempotency_key)
    operation = "create_transaction"
    db_user = await lock_user(session, user_id)
    replay = await replay_response(session, user_id, key, operation, request_hash)
    if replay is not None:
        return replay

    if transaction.amount == 0:
        raise BadRequestDataException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Transaction can not have zero amount"
        )

    if db_user.status == UserStatus.BLOCKED:
        raise CreateTransactionForBlockedUserException(
            status_code=status.HTTP_403_FORBIDDEN, detail="User with id=`{0}` is blocked".format(user_id)
        )

    await apply_balance_delta(session, user_id, transaction.currency.value, transaction.amount)

    created_at = datetime.datetime.now(datetime.timezone.utc)
    entry = Transaction(
        user_id=user_id,
        currency=transaction.currency.value,
        amount=transaction.amount,
        status=TransactionStatus.PROCESSED,
        created_at=created_at,
    )
    session.add(entry)
    await session.flush()
    return await commit_transaction_response(session, entry, key, operation, request_hash, status.HTTP_201_CREATED)


@router.patch("/{user_id}/transactions/{transaction_id}", response_model=TransactionModel)
async def patch_rollback_transaction(
    user_id: int,
    transaction_id: int,
    request: Request,
    session: AsyncSession = Depends(get_session),
    idempotency_key: IdempotencyHeader = None,
):
    key, request_hash = await request_fingerprint(request, idempotency_key)
    operation = "rollback_transaction"
    db_user = await lock_user(session, user_id)
    replay = await replay_response(session, user_id, key, operation, request_hash)
    if replay is not None:
        return replay

    entry = await session.get(Transaction, transaction_id)
    if entry is None:
        raise TransactionNotExistsException(
            status.HTTP_404_NOT_FOUND, f"Transaction with id=`{transaction_id}` does not exist"
        )
    if entry.user_id != user_id:
        raise TransactionDoesNotBelongToUserException(
            status.HTTP_400_BAD_REQUEST,
            f"Transaction with id=`{transaction_id}` does not belong to user with id=`{user_id}`",
        )
    if db_user.status == UserStatus.BLOCKED:
        raise UpdateTransactionForBlockedUserException(
            status.HTTP_403_FORBIDDEN, f"User with id=`{user_id}` is blocked"
        )

    updated_entry = await session.scalar(
        update(Transaction)
        .where(Transaction.id == transaction_id, Transaction.status == TransactionStatus.PROCESSED)
        .values(status=TransactionStatus.ROLLBACKED)
        .returning(Transaction)
        .execution_options(populate_existing=True)
    )
    if updated_entry is None:
        raise TransactionAlreadyRollbackedException(
            status.HTTP_400_BAD_REQUEST, f"Transaction with id=`{transaction_id}` is already rolled back"
        )

    await apply_balance_delta(session, user_id, updated_entry.currency, -updated_entry.amount)
    return await commit_transaction_response(session, updated_entry, key, operation, request_hash, status.HTTP_200_OK)
