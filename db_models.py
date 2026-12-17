from datetime import datetime
from decimal import Decimal
from enum import StrEnum

from sqlalchemy import CheckConstraint, DateTime, Enum, ForeignKey, Index, Numeric, String, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


class UserStatus(StrEnum):
    ACTIVE = "ACTIVE"
    BLOCKED = "BLOCKED"


class User(Base):
    __tablename__ = "user"

    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(String, unique=True)
    status: Mapped[UserStatus] = mapped_column(Enum(UserStatus, name="user_status"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)

    user_balance: Mapped[list["UserBalance"]] = relationship(back_populates="owner")


class UserBalance(Base):
    __tablename__ = "user_balance"
    __table_args__ = (
        UniqueConstraint("user_id", "currency", name="user_balance_user_currency_unique"),
        CheckConstraint("amount >= 0", name="user_balance_amount_non_negative"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("user.id"))
    currency: Mapped[str] = mapped_column(String)
    amount: Mapped[Decimal] = mapped_column(Numeric(20, 8))
    created: Mapped[datetime | None] = mapped_column(DateTime)

    owner: Mapped["User"] = relationship(back_populates="user_balance")


class TransactionStatus(StrEnum):
    PROCESSED = "PROCESSED"
    ROLLBACKED = "ROLLBACKED"


class Transaction(Base):
    __tablename__ = "transaction"
    __table_args__ = (
        CheckConstraint("amount <> 0", name="transaction_amount_non_zero"),
        Index("ix_transaction_created_at", "created_at"),
        Index("ix_transaction_user_id_created_at", "user_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("user.id"))
    currency: Mapped[str] = mapped_column(String)
    amount: Mapped[Decimal] = mapped_column(Numeric(20, 8))
    status: Mapped[TransactionStatus] = mapped_column(Enum(TransactionStatus, name="transaction_status"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
