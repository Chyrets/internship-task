import datetime
import typing

from fastapi import APIRouter, Depends, status
from sqlalchemy import insert, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_session
from db_models import Transaction, User, UserBalance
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
    "/{user_id}/transactions",
    response_model=typing.Optional[TransactionModel] | None,
    status_code=status.HTTP_200_OK,
)
async def post_transaction(
    user_id: int, transaction: RequestTransactionModel, session: AsyncSession = Depends(get_session)
):
    if user_id < 0:
        raise BadRequestDataException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Unprocessable data in request"
        )
    if transaction.currency not in {str(x) for x in CurrencyEnum}:
        raise BadRequestDataException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Currency does not exist"
        )
    if transaction.amount == 0:
        raise BadRequestDataException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Transaction can not have zero amount"
        )

    db_user = await session.execute(select(User).where(User.id == user_id))
    db_user = db_user.scalar()
    if not db_user:
        raise UserNotExistsException(
            status_code=status.HTTP_404_NOT_FOUND, detail="User with id=`{0}` does not exist".format(user_id)
        )
    if db_user.status != "ACTIVE":
        raise CreateTransactionForBlockedUserException(
            status_code=status.HTTP_404_NOT_FOUND, detail="User with id=`{0}` is blocked".format(user_id)
        )

    db_user_balance = await session.execute(
        select(UserBalance).where((UserBalance.user_id == user_id) & (UserBalance.currency == transaction.currency))
    )
    db_user_balance = db_user_balance.scalar()
    if float(db_user_balance.amount) + transaction.amount < 0:
        raise NegativeBalanceException(status_code=status.HTTP_400_BAD_REQUEST, detail="Negative balance")

    await session.execute(
        update(UserBalance).values(**{"amount": transaction.amount}).where(UserBalance.id == db_user_balance.id)
    )
    await session.commit()
    await session.execute(
        insert(Transaction).values(
            **{
                "user_id": db_user.id,
                "currency": transaction.currency,
                "amount": transaction.amount,
                "status": "PROCESSED",
                "created_at": datetime.datetime.now(datetime.timezone.utc),
            }
        )
    )
    await session.commit()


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
