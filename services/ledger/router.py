import datetime
import typing
from hashlib import sha256

from fastapi import APIRouter, Depends, Header, HTTPException, Request, status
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


@router.get(
    "/transactions", response_model=typing.Optional[list[TransactionModel]] | None, status_code=status.HTTP_200_OK
)
async def get_transactions(
    user_id: typing.Optional[int] = None,
    session: AsyncSession = Depends(get_session),
) -> typing.List[TransactionModel]:
    q = select(Transaction).order_by(Transaction.created_at.desc())
    if user_id:
        q = q.where(Transaction.user_id == user_id)

    transactions = await session.execute(q)
    transactions = transactions.scalars()
    results = []
    for t in transactions:
        result = TransactionModel(
            **{
                "id": t.id,
                "user_id": t.user_id,
                "currency": CurrencyEnum(t.currency),
                "amount": t.amount,
                "status": TransactionStatusEnum(t.status),
                "created": t.created_at,
            }
        )
        results.append(result)
    return results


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
    idempotency_key: typing.Annotated[str | None, Header(alias="Idempotency-Key")] = None,
):
    if not idempotency_key or not idempotency_key.strip():
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Idempotency-Key is required")
    operation = "create_transaction"
    request_hash = sha256(f"{request.method}\n{request.url.path}\n".encode() + await request.body()).hexdigest()

    # Serialize creates and status changes for this user before checking for a replay.
    db_user = await session.scalar(select(User).where(User.id == user_id).with_for_update())
    if db_user is None:
        raise UserNotExistsException(
            status_code=status.HTTP_404_NOT_FOUND, detail="User with id=`{0}` does not exist".format(user_id)
        )
    saved = await session.scalar(
        select(IdempotencyKey).where(
            IdempotencyKey.user_id == user_id,
            IdempotencyKey.key == idempotency_key,
            IdempotencyKey.operation == operation,
        )
    )
    if saved is not None:
        if saved.request_hash != request_hash:
            raise HTTPException(status.HTTP_409_CONFLICT, "Idempotency-Key was already used with a different request")
        return JSONResponse(content=saved.response_body, status_code=saved.response_status)

    if transaction.amount == 0:
        raise BadRequestDataException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Transaction can not have zero amount"
        )

    if db_user.status == UserStatus.BLOCKED:
        raise CreateTransactionForBlockedUserException(
            status_code=status.HTTP_403_FORBIDDEN, detail="User with id=`{0}` is blocked".format(user_id)
        )

    new_amount = UserBalance.amount + transaction.amount
    updated_amount = await session.scalar(
        update(UserBalance)
        .where(UserBalance.user_id == user_id, UserBalance.currency == transaction.currency, new_amount >= 0)
        .values(amount=new_amount)
        .returning(UserBalance.amount)
    )
    if updated_amount is None:
        raise NegativeBalanceException(status_code=status.HTTP_400_BAD_REQUEST, detail="Negative balance")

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
    response = TransactionModel(
        id=entry.id,
        user_id=user_id,
        currency=transaction.currency,
        amount=transaction.amount,
        status=TransactionStatusEnum.processed,
        created=created_at,
    )
    session.add(
        IdempotencyKey(
            user_id=user_id,
            key=idempotency_key,
            operation=operation,
            request_hash=request_hash,
            response_status=status.HTTP_201_CREATED,
            response_body=response.model_dump(mode="json"),
            created_at=created_at,
        )
    )
    await session.commit()
    return response


@router.patch("/{user_id}/transactions/{transaction_id}", response_model=typing.Optional[TransactionModel] | None)
async def patch_rollback_transaction(user_id: int, transaction_id: int, session: AsyncSession = Depends(get_session)):
    if user_id < 0 or transaction_id < 0:
        raise BadRequestDataException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Unprocessable data in request"
        )
    db_user = await session.execute(select(User).where(User.id == user_id))
    db_user = db_user.scalar()
    if not db_user:
        raise UserNotExistsException(
            status_code=status.HTTP_404_NOT_FOUND, detail="User with id=`{0}` does not exist".format(user_id)
        )
    db_transaction = await session.execute(select(Transaction).where(Transaction.id == transaction_id))
    db_transaction = db_transaction.scalar()
    if not db_transaction:
        raise TransactionNotExistsException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Transaction with id=`{0}` does not exist".format(transaction_id),
        )
    if db_transaction.user_id != db_user.id:
        raise TransactionDoesNotBelongToUserException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Transaction with id=`{0}` does not belong to user with id=`{1}`".format(transaction_id, user_id),
        )
    if db_transaction.status == "ROLLBACKED":
        raise TransactionAlreadyRollbackedException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Transaction with id=`{0}` is already rollbacked".format(transaction_id),
        )
    if db_user.status == "BLOCKED":
        raise UpdateTransactionForBlockedUserException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="User with id=`{0}` is blocked".format(user_id)
        )

    db_user_balance = await session.execute(
        select(UserBalance).where((UserBalance.user_id == user_id) & (UserBalance.currency == db_transaction.currency))
    )
    db_user_balance = db_user_balance.scalar()
    new_amount = float(db_user_balance.amount)
    if db_transaction.amount < 0:
        new_amount += abs(float(db_transaction.amount))
    else:
        new_amount -= float(db_transaction.amount)
    if new_amount < 0:
        raise NegativeBalanceException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=f"Negative balance: {new_amount}"
        )
    await session.execute(
        update(UserBalance).values(**{"amount": new_amount}).where(UserBalance.id == db_user_balance.id)
    )
    await session.commit()
    await session.execute(update(Transaction).values(**{"status": "ROLLBACKED"}))
    await session.commit()
