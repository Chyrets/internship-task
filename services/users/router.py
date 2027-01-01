import datetime
import logging
import typing

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.db.session import get_session
from app.events import dispatch_event
from db_models import OutboxStatus, User, UserStatus
from exceptions import (
    UserAlreadyActiveException,
    UserAlreadyBlockedException,
    UserAlreadyExistsException,
    UserNotExistsException,
)
from libs.contracts import EventType
from libs.outbox import append_event
from libs.outbox.relay import publish_new_event
from python_models import (
    RequestUserModel,
    RequestUserUpdateModel,
    ResponseUserModel,
    UserModel,
    UserStatusEnum,
)

logger = logging.getLogger(__name__)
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


@router.post(
    "/users",
    response_model=UserModel,
    status_code=status.HTTP_201_CREATED,
    responses={503: {"description": "User saved. Wallets are unavailable."}},
)
async def post_user(user: RequestUserModel, session: AsyncSession = Depends(get_session)):
    created_at = datetime.datetime.now(datetime.timezone.utc)
    async with session.begin():
        user_id = await session.scalar(
            insert(User)
            .values(email=user.email, status=UserStatus.ACTIVE, created_at=created_at)
            .on_conflict_do_nothing(index_elements=[User.email])
            .returning(User.id)
        )
        if user_id is None:
            raise UserAlreadyExistsException(
                status_code=status.HTTP_409_CONFLICT, detail="User with email=`{0}` already exists".format(user.email)
            )
        event_id = append_event(
            session,
            EventType.USER_REGISTERED,
            aggregate_type="user",
            aggregate_id=user_id,
            producer="users",
            payload={"user_id": user_id, "status": UserStatus.ACTIVE.value},
            occurred_at=created_at,
        )

    try:
        delivery = await publish_new_event(session, event_id, dispatch_event)
    except (SQLAlchemyError, OSError):
        logger.exception("Could not deliver registration event %s", event_id)
        delivery = None
    if delivery != OutboxStatus.PUBLISHED:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={"message": "User saved. Wallets are unavailable.", "user_id": user_id},
        )
    return UserModel(id=user_id, email=user.email, status=UserStatusEnum.ACTIVE, created=created_at)


@router.patch("/users/{user_id}", response_model=typing.Optional[UserModel] | None)
async def patch_user(user_id: int, user: RequestUserUpdateModel, session: AsyncSession = Depends(get_session)):
    async with session.begin():
        db_user = await session.scalar(select(User).where(User.id == user_id).with_for_update())
        if db_user is None:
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
        db_user.status = UserStatus(user.status)
        append_event(
            session,
            EventType.USER_BLOCKED if db_user.status == UserStatus.BLOCKED else EventType.USER_UNBLOCKED,
            aggregate_type="user",
            aggregate_id=user_id,
            producer="users",
            payload={"user_id": user_id, "status": db_user.status.value},
        )
        return UserModel(id=db_user.id, email=db_user.email, status=user.status, created=db_user.created_at)
