from decimal import Decimal

import pytest
from pydantic import ValidationError

from python_models import RequestTransactionModel, RequestUserModel, ResponseUserBalanceModel, UserBalanceModel


@pytest.mark.parametrize("email", [" A@B.com ", " A @ B.com ", "a@b.com"])
def test_user_email_is_normalized(email):
    assert RequestUserModel(email=email).email == "a@b.com"


@pytest.mark.parametrize("email", ["", "   ", " \t \n "])
def test_user_email_cannot_be_empty(email):
    with pytest.raises(ValidationError, match="Email cannot be empty"):
        RequestUserModel(email=email)


@pytest.mark.parametrize("amount", ["123456789.12345678", "-123456789.12345678"])
def test_transaction_amount_keeps_decimal_precision_and_sign(amount):
    transaction = RequestTransactionModel(currency="USD", amount=amount)

    assert transaction.amount == Decimal(amount)
    assert transaction.model_dump(mode="json")["amount"] == amount


@pytest.mark.parametrize("amount", ["0", "1.25", None])
def test_balance_accepts_non_negative_amounts(amount):
    balance = UserBalanceModel(id=1, amount=amount)

    assert balance.amount == (Decimal(amount) if amount is not None else None)


@pytest.mark.parametrize("amount", ["-0.01", -1])
def test_balance_rejects_negative_amounts(amount):
    with pytest.raises(ValidationError, match="Amount cannot be negative"):
        UserBalanceModel(id=1, amount=amount)


def test_response_balance_accepts_database_decimal():
    balance = ResponseUserBalanceModel(currency="USD", amount=Decimal("0.12345678"))

    assert balance.model_dump(mode="json")["amount"] == "0.12345678"
