import asyncio
import os
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from uuid import uuid4

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import event, func, select, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.schema import CreateSchema, DropSchema

from app.db.session import get_session
from app.events import dispatch_event
from app.main import create_app
from db_models import DeadLetter, InboxEvent, OutboxEvent, OutboxStatus, User, UserBalance
from libs.contracts import EventType
from libs.outbox.relay import publish_next
from python_models import CurrencyEnum


@pytest_asyncio.fixture(params=[False, True], ids=["sqlite", "postgres"])
async def registration_app(request, tmp_path):
    database_url = os.getenv("TEST_DATABASE_URL") if request.param else f"sqlite+aiosqlite:///{tmp_path / 'users.db'}"
    if not database_url:
        pytest.skip("Set TEST_DATABASE_URL to an async PostgreSQL test database")
    schema = f"test_registration_{uuid4().hex}" if request.param else None
    engine = create_async_engine(database_url, execution_options={"schema_translate_map": {None: schema}})
    tables = [model.__table__ for model in (User, UserBalance, InboxEvent, OutboxEvent, DeadLetter)]
    try:
        async with engine.begin() as connection:
            if schema:
                await connection.execute(CreateSchema(schema))
            await connection.run_sync(lambda conn: User.metadata.create_all(conn, tables=tables))

        sessions = async_sessionmaker(engine, expire_on_commit=False)
        app = create_app()

        async def override_session():
            async with sessions() as session:
                yield session

        app.dependency_overrides[get_session] = override_session
        yield app, sessions, engine
    finally:
        try:
            if schema:
                async with engine.begin() as connection:
                    await connection.execute(DropSchema(schema, cascade=True, if_exists=True))
        finally:
            await engine.dispose()


async def make_event_due(sessions, event_id):
    async with sessions.begin() as session:
        await session.execute(
            update(OutboxEvent).where(OutboxEvent.id == event_id).values(next_attempt_at=OutboxEvent.created_at)
        )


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
        registration = (await session.scalars(select(OutboxEvent))).one()
        assert registration.event_type == EventType.USER_REGISTERED
        assert registration.payload == {"user_id": users[0].id, "status": "ACTIVE"}
        assert registration.status == OutboxStatus.PUBLISHED
        assert registration.published_at is not None
        assert await session.get(InboxEvent, registration.id) is not None
    assert len(users) == 1
    assert len(balances) == 10
    assert {balance.currency for balance in balances} == {currency.value for currency in CurrencyEnum}
    assert all(balance.user_id == users[0].id and balance.amount == Decimal("0") for balance in balances)


@pytest.mark.asyncio
async def test_registration_keeps_user_and_retries_if_wallet_insert_fails(registration_app):
    app, sessions, engine = registration_app

    def fail_wallet_insert(conn, cursor, statement, parameters, context, executemany):
        if statement.lstrip().upper().startswith("INSERT INTO") and "user_balance" in statement.split()[2]:
            raise RuntimeError("wallet insert failed")

    event.listen(engine.sync_engine, "before_cursor_execute", fail_wallet_insert)
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            response = await client.post("/users", json={"email": "test@example.com"})
            assert response.status_code == 503
            user_id = response.json()["detail"]["user_id"]
            user = (await client.get("/users", params={"user_id": user_id})).json()[0]
            assert user["balances"] == []
            assert (await client.post("/users", json={"email": "test@example.com"})).status_code == 409
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", fail_wallet_insert)

    async with sessions() as session:
        registration = (await session.scalars(select(OutboxEvent))).one()
        assert registration.status == OutboxStatus.PENDING
        assert registration.attempts == 1
        assert registration.last_error == "RuntimeError: wallet insert failed"
        assert await session.get(InboxEvent, registration.id) is None

    await make_event_due(sessions, registration.id)
    async with sessions() as session:
        assert await publish_next(session, dispatch_event)
        assert (await session.get(OutboxEvent, registration.id)).status == OutboxStatus.PUBLISHED
        assert await session.scalar(select(func.count()).select_from(UserBalance)) == len(CurrencyEnum)


@pytest.mark.asyncio
async def test_registration_rolls_back_user_if_outbox_insert_fails(registration_app):
    app, sessions, _ = registration_app

    def fail_outbox_insert(mapper, connection, target):
        raise RuntimeError("outbox insert failed")

    event.listen(OutboxEvent, "before_insert", fail_outbox_insert)
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            with pytest.raises(RuntimeError, match="outbox insert failed"):
                await client.post("/users", json={"email": "test@example.com"})
    finally:
        event.remove(OutboxEvent, "before_insert", fail_outbox_insert)

    async with sessions() as session:
        assert await session.scalar(select(func.count()).select_from(User)) == 0
        assert await session.scalar(select(func.count()).select_from(OutboxEvent)) == 0


@pytest.mark.asyncio
async def test_relay_recovers_committed_registration_after_interruption(registration_app, monkeypatch):
    app, sessions, _ = registration_app

    async def interrupt_before_delivery(session, event_id, handler):
        raise RuntimeError("process exited before delivery")

    monkeypatch.setattr("services.users.router.publish_new_event", interrupt_before_delivery)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        with pytest.raises(RuntimeError, match="process exited before delivery"):
            await client.post("/users", json={"email": "recover@example.com"})

    async with sessions() as session:
        registration = (await session.scalars(select(OutboxEvent))).one()
        assert registration.status == OutboxStatus.PENDING
        assert await session.get(User, registration.aggregate_id) is not None
        assert await session.scalar(select(func.count()).select_from(UserBalance)) == 0

    delivered = []

    async def capture_delivery(envelope, session):
        await dispatch_event(envelope, session)
        delivered.append(envelope)

    async with sessions() as session:
        assert await publish_next(session, capture_delivery)

    async with sessions.begin() as session:
        await session.execute(update(UserBalance).where(UserBalance.currency == "USD").values(amount=42))
        await dispatch_event(delivered[0], session)

    async with sessions() as session:
        assert await session.scalar(select(func.count()).select_from(InboxEvent)) == 1
        assert await session.scalar(select(func.count()).select_from(UserBalance)) == len(CurrencyEnum)
        assert await session.scalar(select(UserBalance.amount).where(UserBalance.currency == "USD")) == 42


@pytest.mark.asyncio
async def test_relay_dead_letters_fifth_failure_and_processes_following_event(registration_app, monkeypatch):
    app, sessions, _ = registration_app

    async def defer_inline_delivery(session, event_id, handler):
        return OutboxStatus.PENDING

    monkeypatch.setattr("services.users.router.publish_new_event", defer_inline_delivery)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        poison = (await client.post("/users", json={"email": "poison@example.com"})).json()["detail"]["user_id"]
        healthy = (await client.post("/users", json={"email": "healthy@example.com"})).json()["detail"]["user_id"]

    async def fail_after_wallet_write(envelope, session):
        await dispatch_event(envelope, session)
        if envelope.payload["user_id"] == poison:
            raise RuntimeError("handler failed after writing wallets")

    async with sessions() as session:
        poison_id = await session.scalar(select(OutboxEvent.id).where(OutboxEvent.aggregate_id == poison))

    for attempt in range(1, 6):
        await make_event_due(sessions, poison_id)
        async with sessions() as session:
            assert await publish_next(session, fail_after_wallet_write)
            row = await session.get(OutboxEvent, poison_id)
            assert row.attempts == attempt
            assert row.status == (OutboxStatus.DEAD if attempt == 5 else OutboxStatus.PENDING)
            assert row.published_at is None
            assert await session.get(InboxEvent, poison_id) is None
            letter = await session.get(DeadLetter, poison_id)
            if attempt < 5:
                assert letter is None
            else:
                assert letter.attempts == 5
                assert letter.error == row.last_error == "RuntimeError: handler failed after writing wallets"
                assert letter.envelope["event_id"] == str(poison_id)
                assert letter.envelope["payload"] == row.payload
            assert await session.scalar(select(func.count()).select_from(UserBalance)) == 0

    async with sessions() as session:
        assert await publish_next(session, fail_after_wallet_write)
        assert not await publish_next(session, fail_after_wallet_write)
        assert set(await session.scalars(select(UserBalance.user_id))) == {healthy}
        assert await session.scalar(select(func.count()).select_from(DeadLetter)) == 1


@pytest.mark.parametrize("registration_app", [True], ids=["postgres"], indirect=True)
async def test_registration_and_worker_share_delivery(registration_app, monkeypatch):
    from libs.outbox.relay import publish_new_event

    app, sessions, _ = registration_app
    claimed = asyncio.Event()
    release = asyncio.Event()

    async def hold_delivery(envelope, session):
        claimed.set()
        await release.wait()
        await dispatch_event(envelope, session)

    async def worker():
        async with sessions() as session:
            assert await publish_next(session, hold_delivery)

    async def publish_with_worker(session, event_id, handler):
        async with asyncio.TaskGroup() as tasks:
            tasks.create_task(worker())
            try:
                await asyncio.wait_for(claimed.wait(), timeout=5)
                async with sessions() as other_session:
                    assert not await asyncio.wait_for(publish_next(other_session, handler), timeout=5)
                inline = tasks.create_task(publish_new_event(session, event_id, handler))
                await asyncio.sleep(0)
            finally:
                release.set()
        return inline.result()

    monkeypatch.setattr("services.users.router.publish_new_event", publish_with_worker)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.post("/users", json={"email": "concurrent@example.com"})).status_code == 201

    async with sessions() as session:
        assert await session.scalar(select(func.count()).select_from(InboxEvent)) == 1
        assert await session.scalar(select(func.count()).select_from(UserBalance)) == len(CurrencyEnum)


@pytest.mark.asyncio
async def test_status_update_handles_missing_and_repeated_status(registration_app):
    app, sessions, _ = registration_app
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

    async with sessions() as session:
        changes = (
            await session.scalars(
                select(OutboxEvent)
                .where(OutboxEvent.event_type != EventType.USER_REGISTERED)
                .order_by(OutboxEvent.created_at)
            )
        ).all()
        assert [change.event_type for change in changes] == [EventType.USER_BLOCKED, EventType.USER_UNBLOCKED]
        assert [change.payload for change in changes] == [
            {"user_id": user["id"], "status": "BLOCKED"},
            {"user_id": user["id"], "status": "ACTIVE"},
        ]


@pytest.mark.asyncio
async def test_user_listing_filters_paginates_and_orders_balances(registration_app):
    app, sessions, engine = registration_app
    now = datetime.now(timezone.utc)
    async with sessions() as session:
        first = User(email="first@example.com", status="ACTIVE", created_at=now - timedelta(days=1))
        second = User(email="second@example.com", status="BLOCKED", created_at=now)
        session.add_all([first, second])
        await session.flush()
        session.add_all(
            [
                UserBalance(user_id=second.id, currency="USD", amount=0),
                UserBalance(user_id=second.id, currency="EUR", amount=2),
            ]
        )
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
