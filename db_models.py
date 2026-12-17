from datetime import datetime
from decimal import Decimal

from sqlalchemy import DateTime, ForeignKey, Numeric, String, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "user"

    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str | None] = mapped_column(String, unique=True)
    status: Mapped[str | None] = mapped_column(String)
    created: Mapped[datetime | None] = mapped_column(DateTime)

    user_balance: Mapped[list["UserBalance"]] = relationship(back_populates="owner")


class UserBalance(Base):
    __tablename__ = "user_balance"
    __table_args__ = (UniqueConstraint("user_id", "currency", name="user_balance_user_currency_unique"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("user.id"))
    currency: Mapped[str | None] = mapped_column(String)
    amount: Mapped[Decimal | None] = mapped_column(Numeric(20, 8))
    created: Mapped[datetime | None] = mapped_column(DateTime)

    owner: Mapped["User"] = relationship(back_populates="user_balance")


class Transaction(Base):
    __tablename__ = "transaction"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column()
    currency: Mapped[str | None] = mapped_column(String)
    amount: Mapped[Decimal | None] = mapped_column(Numeric(20, 8))
    status: Mapped[str | None] = mapped_column(String)
    created: Mapped[datetime | None] = mapped_column(DateTime)
