from decimal import Decimal

import pytest
from pydantic import ValidationError

from python_models import RequestTransactionModel, ResponseUserBalanceModel, UserBalanceModel


def test_transaction_amount_keeps_decimal_precision():
    transaction = RequestTransactionModel(currency="USD", amount="123456789.12345678")

    assert transaction.amount == Decimal("123456789.12345678")
    assert transaction.model_dump(mode="json")["amount"] == "123456789.12345678"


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
