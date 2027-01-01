import asyncio
import os
from decimal import Decimal
from uuid import uuid4

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import JSON, MetaData, event, func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.schema import CreateSchema, DropSchema

from app.db.session import get_session
from app.main import create_app
from db_models import IdempotencyKey, InboxEvent, OutboxEvent, Transaction, User, UserBalance
from libs.contracts import EventType
from python_models import CurrencyEnum

POSTGRES_URL = os.getenv("TEST_DATABASE_URL")


@pytest_asyncio.fixture(params=[False, True], ids=["sqlite", "postgres"])
async def ledger(request, tmp_path):
    postgres = request.param
    if postgres and not POSTGRES_URL:
        pytest.skip("Set TEST_DATABASE_URL to an async PostgreSQL test database")

    schema = f"test_ledger_{uuid4().hex}" if postgres else None
    url = POSTGRES_URL if postgres else f"sqlite+aiosqlite:///{tmp_path / 'ledger.db'}"
    engine = create_async_engine(url, execution_options={"schema_translate_map": {None: schema}})
    metadata = MetaData()
    for model in (User, UserBalance, Transaction, IdempotencyKey, OutboxEvent, InboxEvent):
        model.__table__.to_metadata(metadata)
    if not postgres:
        metadata.tables["idempotency_key"].c.response_body.type = JSON()

    try:
        async with engine.begin() as connection:
            if schema:
                await connection.execute(CreateSchema(schema))
            await connection.run_sync(metadata.create_all)

        sessions = async_sessionmaker(engine, expire_on_commit=False)
        app = create_app()

        async def override_session():
            async with sessions() as session:
                yield session

        app.dependency_overrides[get_session] = override_session
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            registration = await client.post("/users", json={"email": "ledger@example.com"})
            assert registration.status_code == 201
            yield client, sessions, registration.json()["id"]
    finally:
        try:
            if schema:
                async with engine.begin() as connection:
                    await connection.execute(DropSchema(schema, cascade=True, if_exists=True))
        finally:
            await engine.dispose()


async def post_transaction(client, user_id, amount, key=None):
    return await client.post(
        f"/users/{user_id}/transactions",
        json={"currency": "USD", "amount": amount},
        headers={"Idempotency-Key": key} if key is not None else {},
    )


async def ledger_state(sessions, user_id):
    async with sessions() as session:
        balance = await session.scalar(
            select(UserBalance.amount).where(UserBalance.user_id == user_id, UserBalance.currency == "USD")
        )
        transactions = await session.scalar(select(func.count()).select_from(Transaction))
        keys = await session.scalar(select(func.count()).select_from(IdempotencyKey))
    return balance, transactions, keys


async def test_create_transaction_and_replay(ledger):
    client, sessions, user_id = ledger
    deposit = await post_transaction(client, user_id, "10.12345678", "deposit")
    assert deposit.status_code == 201
    assert deposit.json()["status"] == "PROCESSED"
    assert deposit.json()["amount"] == "10.12345678"
    assert await ledger_state(sessions, user_id) == (Decimal("10.12345678"), 1, 1)

    withdrawal = await post_transaction(client, user_id, "-4.12345678", "withdrawal")
    assert withdrawal.status_code == 201
    assert await ledger_state(sessions, user_id) == (Decimal("6"), 2, 2)
    assert (await post_transaction(client, user_id, "-7", "overdraw")).status_code == 400

    replay = await post_transaction(client, user_id, "10.12345678", "deposit")
    assert replay.status_code == 201
    assert replay.json() == deposit.json()
    assert (await post_transaction(client, user_id, "11", "deposit")).status_code == 409
    assert await ledger_state(sessions, user_id) == (Decimal("6"), 2, 2)


async def test_invalid_transactions_leave_ledger_unchanged(ledger):
    client, sessions, user_id = ledger
    assert (await post_transaction(client, user_id, "1")).status_code == 400
    assert (await post_transaction(client, user_id, "0", "zero")).status_code == 422
    assert (await post_transaction(client, user_id, "0.000000001", "tiny")).status_code == 422
    assert (await post_transaction(client, user_id + 1, "1", "missing")).status_code == 404
    assert (await client.patch(f"/users/{user_id}", json={"status": "BLOCKED"})).status_code == 200
    assert (await post_transaction(client, user_id, "1", "blocked")).status_code == 403
    assert await ledger_state(sessions, user_id) == (Decimal("0"), 0, 0)
    async with sessions() as session:
        assert (
            await session.scalar(select(func.count()).select_from(OutboxEvent).where(OutboxEvent.producer == "ledger"))
            == 0
        )


@pytest.mark.parametrize("failed_model", [IdempotencyKey, OutboxEvent])
async def test_failed_write_rolls_back_balance_transaction_and_event(ledger, failed_model):
    client, sessions, user_id = ledger

    def fail_insert(mapper, connection, target):
        raise RuntimeError("insert failed")

    event.listen(failed_model, "before_insert", fail_insert)
    try:
        with pytest.raises(RuntimeError, match="insert failed"):
            await post_transaction(client, user_id, "10", "deposit")
    finally:
        event.remove(failed_model, "before_insert", fail_insert)

    assert await ledger_state(sessions, user_id) == (Decimal("0"), 0, 0)
    async with sessions() as session:
        assert (
            await session.scalar(select(func.count()).select_from(OutboxEvent).where(OutboxEvent.producer == "ledger"))
            == 0
        )
    assert (await post_transaction(client, user_id, "10", "deposit")).status_code == 201


async def test_transaction_events_are_emitted_once_across_replays(ledger):
    client, sessions, user_id = ledger
    deposit = await post_transaction(client, user_id, "10.12345678", "deposit")
    assert deposit.status_code == 201
    entry_id = deposit.json()["id"]
    path = f"/{user_id}/transactions/{entry_id}"
    assert (await post_transaction(client, user_id, "10.12345678", "deposit")).status_code == 201
    assert (await post_transaction(client, user_id, "11", "deposit")).status_code == 409
    rollback = await client.patch(path, headers={"Idempotency-Key": "rollback"})
    assert rollback.status_code == 200
    assert (await client.patch(path, headers={"Idempotency-Key": "rollback"})).json() == rollback.json()
    assert (await client.patch(path, headers={"Idempotency-Key": "rollback-again"})).status_code == 400

    async with sessions() as session:
        events = (
            await session.scalars(
                select(OutboxEvent).where(OutboxEvent.producer == "ledger").order_by(OutboxEvent.created_at)
            )
        ).all()
    assert [row.event_type for row in events] == [EventType.TRANSACTION_PROCESSED, EventType.TRANSACTION_ROLLED_BACK]
    for row in events:
        assert (row.aggregate_type, row.aggregate_id) == ("transaction", entry_id)
        assert row.payload["transaction_id"] == entry_id
        assert row.payload["user_id"] == user_id
        assert row.payload["currency"] == "USD"
        assert row.payload["amount"] == "10.12345678"
    assert events[0].payload["created_at"] == events[1].payload["created_at"]


@pytest.mark.parametrize("ledger", [True], ids=["postgres"], indirect=True)
async def test_registration_normalizes_email_and_creates_ten_wallets_on_postgres(ledger):
    client, sessions, _ = ledger
    registration = await client.post("/users", json={"email": " A@B.com "})
    assert registration.status_code == 201
    assert registration.json()["email"] == "a@b.com"
    assert (await client.post("/users", json={"email": "a@b.com"})).status_code == 409

    user_id = registration.json()["id"]
    async with sessions() as session:
        wallets = (await session.scalars(select(UserBalance).where(UserBalance.user_id == user_id))).all()
        assert len(wallets) == 10
        assert {wallet.currency for wallet in wallets} == {currency.value for currency in CurrencyEnum}
        assert all(wallet.amount == Decimal("0") for wallet in wallets)
        assert await session.scalar(select(func.count()).select_from(User).where(User.email == "a@b.com")) == 1


@pytest.mark.parametrize("ledger", [True], ids=["postgres"], indirect=True)
async def test_concurrent_withdrawals_and_replays_on_postgres(ledger):
    client, sessions, user_id = ledger
    deposits = await asyncio.gather(*(post_transaction(client, user_id, "10", "deposit") for _ in range(2)))
    assert [response.status_code for response in deposits] == [201, 201]
    assert deposits[0].json() == deposits[1].json()

    withdrawals = await asyncio.gather(
        post_transaction(client, user_id, "-7", "withdrawal-a"),
        post_transaction(client, user_id, "-7", "withdrawal-b"),
    )
    assert sorted(response.status_code for response in withdrawals) == [201, 400]
    assert await ledger_state(sessions, user_id) == (Decimal("3"), 2, 2)


async def test_rollback_refunds_withdrawal_and_reverses_deposit(ledger):
    client, sessions, user_id = ledger
    deposit = (await post_transaction(client, user_id, "10", "deposit")).json()
    withdrawal = (await post_transaction(client, user_id, "-4", "withdrawal")).json()
    deposit_path = f"/{user_id}/transactions/{deposit['id']}"
    withdrawal_path = f"/{user_id}/transactions/{withdrawal['id']}"
    headers = {"Idempotency-Key": "withdrawal"}

    assert (await client.patch(deposit_path, headers={"Idempotency-Key": "deposit"})).status_code == 400
    assert await ledger_state(sessions, user_id) == (Decimal("6"), 2, 2)
    assert (await client.patch(withdrawal_path)).status_code == 400

    rolled_back = await client.patch(withdrawal_path, headers=headers)
    assert rolled_back.status_code == 200
    assert rolled_back.json()["status"] == "ROLLBACKED"
    assert await ledger_state(sessions, user_id) == (Decimal("10"), 2, 3)
    listing = (await client.get("/transactions")).json()
    assert {entry["id"]: entry["status"] for entry in listing} == {
        deposit["id"]: "PROCESSED",
        withdrawal["id"]: "ROLLBACKED",
    }

    replay = await client.patch(withdrawal_path, headers=headers)
    assert replay.status_code == 200
    assert replay.json() == rolled_back.json()
    assert (await client.patch(deposit_path, headers=headers)).status_code == 409
    assert (await client.patch(withdrawal_path, headers={"Idempotency-Key": "again"})).status_code == 400

    assert (await client.patch(deposit_path, headers={"Idempotency-Key": "deposit"})).status_code == 200
    assert await ledger_state(sessions, user_id) == (Decimal("0"), 2, 4)


async def test_rollback_checks_user_and_transaction(ledger):
    client, sessions, user_id = ledger
    other = (await client.post("/users", json={"email": "other@example.com"})).json()
    deposit = (await post_transaction(client, user_id, "10", "deposit")).json()
    headers = {"Idempotency-Key": "rollback"}
    path = f"/{user_id}/transactions/{deposit['id']}"

    assert (await client.patch(f"/999/transactions/{deposit['id']}", headers=headers)).status_code == 404
    assert (await client.patch(f"/{user_id}/transactions/999", headers=headers)).status_code == 404
    assert (await client.patch(f"/{other['id']}/transactions/{deposit['id']}", headers=headers)).status_code == 400
    assert (await client.patch(f"/users/{user_id}", json={"status": "BLOCKED"})).status_code == 200
    assert (await client.patch(path, headers=headers)).status_code == 403
    assert (await post_transaction(client, user_id, "2", "while-blocked")).status_code == 403
    assert await ledger_state(sessions, user_id) == (Decimal("10"), 1, 1)

    assert (await client.patch(f"/users/{user_id}", json={"status": "ACTIVE"})).status_code == 200
    assert (await post_transaction(client, user_id, "2", "while-blocked")).status_code == 201
    assert (await client.patch(path, headers=headers)).status_code == 200
    assert await ledger_state(sessions, user_id) == (Decimal("2"), 2, 3)


async def test_transaction_listing_filters_and_paginates(ledger):
    client, _, user_id = ledger
    other = (await client.post("/users", json={"email": "other@example.com"})).json()
    first = (await post_transaction(client, user_id, "1", "first")).json()
    second = (await post_transaction(client, other["id"], "2", "second")).json()
    third = (await post_transaction(client, user_id, "3", "third")).json()

    listing = await client.get("/transactions")
    assert listing.status_code == 200
    assert [entry["id"] for entry in listing.json()] == [third["id"], second["id"], first["id"]]
    page = await client.get("/transactions", params={"user_id": user_id, "limit": 1, "offset": 1})
    assert [entry["id"] for entry in page.json()] == [first["id"]]
    assert (await client.get("/transactions", params={"user_id": 0})).json() == []
    assert (await client.get("/transactions", params={"limit": 0})).status_code == 422
    assert (await client.get("/transactions", params={"offset": -1})).status_code == 422
