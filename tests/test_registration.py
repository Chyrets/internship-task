from datetime import datetime, timedelta, timezone
from decimal import Decimal

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import event, func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.db.session import get_session
from app.main import create_app
from db_models import User, UserBalance
from python_models import CurrencyEnum


@pytest_asyncio.fixture
async def registration_app():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(
            lambda conn: User.metadata.create_all(conn, tables=[User.__table__, UserBalance.__table__])
        )
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    app = create_app()

    async def override_session():
        async with sessions() as session:
            try:
                yield session
            except Exception:
                await session.rollback()
                raise

    app.dependency_overrides[get_session] = override_session
    yield app, sessions, engine
    await engine.dispose()


@pytest.mark.asyncio
async def test_registration_creates_normalized_user_and_ten_wallets(registration_app):
    app, sessions, _ = registration_app
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post("/users", json={"email": " A@B.com "})
        duplicate = await client.post("/users", json={"email": "a@b.com"})

    assert response.status_code == 201
    assert response.json()["email"] == "a@b.com"
    assert duplicate.status_code == 409
    async with sessions() as session:
        users = (await session.scalars(select(User))).all()
        balances = (await session.scalars(select(UserBalance))).all()
    assert len(users) == 1
    assert len(balances) == 10
    assert {balance.currency for balance in balances} == {currency.value for currency in CurrencyEnum}
    assert all(balance.user_id == users[0].id and balance.amount == Decimal("0") for balance in balances)


@pytest.mark.asyncio
async def test_registration_rolls_back_user_if_wallet_insert_fails(registration_app):
    app, sessions, engine = registration_app

    def fail_wallet_insert(conn, cursor, statement, parameters, context, executemany):
        if statement.lstrip().upper().startswith("INSERT INTO USER_BALANCE"):
            raise RuntimeError("wallet insert failed")

    event.listen(engine.sync_engine, "before_cursor_execute", fail_wallet_insert)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        with pytest.raises(RuntimeError, match="wallet insert failed"):
            await client.post("/users", json={"email": "test@example.com"})
    event.remove(engine.sync_engine, "before_cursor_execute", fail_wallet_insert)

    async with sessions() as session:
        assert await session.scalar(select(func.count()).select_from(User)) == 0
        assert await session.scalar(select(func.count()).select_from(UserBalance)) == 0


@pytest.mark.asyncio
async def test_status_update_handles_missing_and_repeated_status(registration_app):
    app, _, _ = registration_app
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        user = (await client.post("/users", json={"email": "status@example.com"})).json()
        path = f"/users/{user['id']}"
        assert (await client.patch("/users/999", json={"status": "BLOCKED"})).status_code == 404
        assert (await client.patch(path, json={"status": "ACTIVE"})).status_code == 400
        blocked = await client.patch(path, json={"status": "BLOCKED"})
        assert blocked.status_code == 200
        assert blocked.json()["status"] == "BLOCKED"
        assert (await client.patch(path, json={"status": "BLOCKED"})).status_code == 400
        active = await client.patch(path, json={"status": "ACTIVE"})
        assert active.status_code == 200
        assert active.json()["status"] == "ACTIVE"


@pytest.mark.asyncio
async def test_user_listing_filters_paginates_and_orders_balances(registration_app):
    app, sessions, engine = registration_app
    now = datetime.now(timezone.utc)
    async with sessions() as session:
        first = User(email="first@example.com", status="ACTIVE", created_at=now - timedelta(days=1))
        second = User(email="second@example.com", status="BLOCKED", created_at=now)
        session.add_all([first, second])
        await session.flush()
        session.add_all([
            UserBalance(user_id=second.id, currency="USD", amount=0),
            UserBalance(user_id=second.id, currency="EUR", amount=2),
        ])
        first_id, second_id = first.id, second.id
        await session.commit()

    selects = []

    def count_selects(conn, cursor, statement, parameters, context, executemany):
        if statement.lstrip().upper().startswith("SELECT"):
            selects.append(statement)

    event.listen(engine.sync_engine, "before_cursor_execute", count_selects)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get("/users")
        assert len(selects) == 2
        users = response.json()
        assert [user["id"] for user in users] == [second_id, first_id]
        assert [balance["currency"] for balance in users[0]["balances"]] == ["EUR", "USD"]
        assert (await client.get("/users", params={"limit": 1, "offset": 1})).json()[0]["id"] == first_id
        for params in ({"user_id": second_id}, {"email": "second@example.com"}, {"status": "BLOCKED"}):
            assert [user["id"] for user in (await client.get("/users", params=params)).json()] == [second_id]
        assert (await client.get("/users", params={"offset": -1})).status_code == 422
        assert (await client.get("/users", params={"limit": 0})).status_code == 422
    event.remove(engine.sync_engine, "before_cursor_execute", count_selects)
