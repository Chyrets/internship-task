import datetime
import typing

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.db.session import get_session
from db_models import User, UserBalance
from exceptions import (
    UserAlreadyActiveException,
    UserAlreadyBlockedException,
    UserAlreadyExistsException,
    UserNotExistsException,
)
from python_models import (
    CurrencyEnum,
    RequestUserModel,
    RequestUserUpdateModel,
    ResponseUserModel,
    UserModel,
    UserStatusEnum,
)

router = APIRouter()


@router.get("/users", response_model=list[ResponseUserModel], status_code=status.HTTP_200_OK)
async def get_users(
    user_id: typing.Optional[int] = None,
    email: typing.Optional[str] = None,
    user_status: typing.Optional[UserStatusEnum] = Query(default=None, alias="status"),
    limit: int = Query(default=100, ge=1),
    offset: int = Query(default=0, ge=0),
    session: AsyncSession = Depends(get_session),
) -> typing.List[ResponseUserModel]:
    q = select(User).options(selectinload(User.user_balance)).order_by(User.created_at.desc(), User.id.desc())
    if user_id is not None:
        q = q.where(User.id == user_id)
    if email is not None:
        q = q.where(User.email == email)
    if user_status is not None:
        q = q.where(User.status == user_status)
    users = (await session.scalars(q.limit(limit).offset(offset))).all()
    return [
        ResponseUserModel(
            id=user.id,
            email=user.email,
            status=UserStatusEnum(user.status),
            created=user.created_at,
            balances=[
                {"currency": balance.currency, "amount": balance.amount}
                for balance in sorted(user.user_balance, key=lambda balance: balance.currency)
            ],
        )
        for user in users
    ]


@router.post("/users", response_model=UserModel, status_code=status.HTTP_201_CREATED)
async def post_user(user: RequestUserModel, session: AsyncSession = Depends(get_session)):
    created_at = datetime.datetime.now(datetime.timezone.utc)
    result = await session.execute(
        insert(User)
        .values(email=user.email, status="ACTIVE", created_at=created_at)
        .on_conflict_do_nothing(index_elements=[User.email])
        .returning(User.id)
    )
    user_id = result.scalar_one_or_none()
    if user_id is None:
        raise UserAlreadyExistsException(
            status_code=status.HTTP_409_CONFLICT, detail="User with email=`{0}` already exists".format(user.email)
        )
    session.add_all(
        [UserBalance(user_id=user_id, currency=currency.value, amount=0) for currency in CurrencyEnum]
    )
    await session.commit()
    return UserModel(id=user_id, email=user.email, status=UserStatusEnum.ACTIVE, created=created_at)


@router.patch("/users/{user_id}", response_model=typing.Optional[UserModel] | None)
async def patch_user(user_id: int, user: RequestUserUpdateModel, session: AsyncSession = Depends(get_session)):
    db_user = await session.execute(select(User).where(User.id == user_id).with_for_update())
    db_user = db_user.scalar()
    if not db_user:
        raise UserNotExistsException(
            status_code=status.HTTP_404_NOT_FOUND, detail="User with id=`{0}` does not exist".format(user_id)
        )
    if db_user.status == "BLOCKED" and user.status == "BLOCKED":
        raise UserAlreadyBlockedException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="User with id=`{0}` is already blocked".format(user_id)
        )
    if db_user.status == "ACTIVE" and user.status == "ACTIVE":
        raise UserAlreadyActiveException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="User with id=`{0}` is already active".format(user_id)
        )
    db_user.status = user.status.value
    await session.commit()
    result = UserModel(
        id=db_user.id, email=db_user.email, status=UserStatusEnum(db_user.status), created=db_user.created_at
    )
    return result
