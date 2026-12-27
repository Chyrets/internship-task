import os
from datetime import datetime, time, timedelta, timezone
from decimal import Decimal
from uuid import uuid4

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.schema import CreateSchema, DropSchema
from taskiq.exceptions import SendTaskError

from app.db.session import get_session
from app.main import create_app
from db_models import Base, Report, ReportStatus, Transaction, TransactionStatus, User, UserStatus
from services.reports import tasks


@pytest_asyncio.fixture
async def reports(monkeypatch):
    database_url = os.getenv("TEST_DATABASE_URL")
    if not database_url:
        pytest.skip("Set TEST_DATABASE_URL to an async PostgreSQL test database")

    schema = f"test_reports_{uuid4().hex}"
    engine = create_async_engine(
        database_url,
        connect_args={"server_settings": {"search_path": schema, "TimeZone": "America/Los_Angeles"}},
    )
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with engine.begin() as connection:
            await connection.execute(CreateSchema(schema))
            await connection.run_sync(
                lambda conn: Base.metadata.create_all(
                    conn, tables=[User.__table__, Transaction.__table__, Report.__table__]
                )
            )

        app = create_app()

        async def override_session():
            async with sessions() as session:
                yield session

        app.dependency_overrides[get_session] = override_session
        monkeypatch.setattr(tasks.sessionmanager, "session", sessions)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            yield client, sessions
    finally:
        try:
            async with engine.begin() as connection:
                await connection.execute(DropSchema(schema, cascade=True, if_exists=True))
        finally:
            await engine.dispose()


async def test_report_submission_and_weekly_totals(reports, monkeypatch):
    client, sessions = reports
    today = datetime.now(timezone.utc).date()
    monday = datetime.combine(today - timedelta(days=today.weekday()), time.min, tzinfo=timezone.utc)
    previous_sunday = monday - timedelta(microseconds=1)

    async with sessions.begin() as session:
        existing = User(email="existing@example.com", status=UserStatus.ACTIVE, created_at=monday - timedelta(weeks=60))
        new = User(email="new@example.com", status=UserStatus.ACTIVE, created_at=monday)
        session.add_all([existing, new])
        await session.flush()
        session.add_all(
            Transaction(user_id=user.id, amount=amount, currency=currency, status=status, created_at=created_at)
            for user, amount, currency, status, created_at in [
                (existing, 20, "USD", TransactionStatus.ROLLBACKED, monday),
                (existing, 5, "USD", TransactionStatus.ROLLBACKED, monday),
                (existing, -4, "EUR", TransactionStatus.PROCESSED, monday),
                (new, 10, "EUR", TransactionStatus.PROCESSED, monday),
                (new, -15, "USD", TransactionStatus.ROLLBACKED, monday),
                (existing, 3, "USD", TransactionStatus.PROCESSED, previous_sunday),
            ]
        )

    enqueued = []

    async def enqueue(report_id):
        enqueued.append(report_id)
        pending = await client.get(f"/reports/{report_id}")
        assert pending.status_code == 200
        assert pending.json()["status"] == "PENDING"
        assert pending.json()["result"] is None

    monkeypatch.setattr(tasks.generate_report, "kiq", enqueue)
    submitted = await client.post("/reports")
    assert submitted.status_code == 202
    report_id = submitted.json()["id"]
    path = submitted.headers["location"]
    assert path == f"/reports/{report_id}"
    assert enqueued == [report_id]
    assert (await client.get(f"/reports/{uuid4()}")).status_code == 404
    assert (await client.get("/transactions/analysis")).status_code == 404

    # A job reclaimed from a terminated worker already has RUNNING status.
    async with sessions.begin() as session:
        await session.execute(update(Report).values(status=ReportStatus.RUNNING))
    await tasks.generate_report(report_id)
    response = (await client.get(path)).json()
    assert response["status"] == "SUCCESS"
    assert response["finished_at"] is not None
    assert response["error"] is None
    weeks = response["result"]
    assert len(weeks) == 52
    assert [week["start_date"] for week in weeks] == [
        (monday.date() - timedelta(weeks=offset)).isoformat() for offset in range(52)
    ]
    current, previous, empty = weeks[:3]
    assert current["end_date"] == (monday.date() + timedelta(days=6)).isoformat()
    assert current["registered_users_count"] == 1
    assert current["deposit_users_count"] == 2
    assert current["transactions_count"] == 5
    assert current["not_rollbacked_transactions_count"] == 2
    assert Decimal(current["not_rollbacked_deposit_amount"]) == Decimal("9.342")
    assert Decimal(current["not_rollbacked_withdraw_amount"]) == Decimal("3.7368")
    assert previous["transactions_count"] == 1
    assert Decimal(previous["not_rollbacked_deposit_amount"]) == 3
    assert all(Decimal(value) == 0 for key, value in empty.items() if key not in {"start_date", "end_date"})

    await tasks.generate_report(report_id)
    assert (await client.get(path)).json() == response


async def test_report_generation_failure_is_persisted(reports, monkeypatch):
    client, sessions = reports
    async with sessions.begin() as session:
        report = Report(status=ReportStatus.PENDING, created_at=datetime.now(timezone.utc))
        session.add(report)
    path = f"/reports/{report.id}"

    async def fail_report(session):
        running = (await client.get(path)).json()
        assert running["status"] == "RUNNING"
        raise RuntimeError("query failure")

    monkeypatch.setattr(tasks, "weekly_report", fail_report)
    with pytest.raises(RuntimeError, match="query failure"):
        await tasks.generate_report(str(report.id))
    failed = (await client.get(path)).json()
    assert failed["status"] == "FAILED"
    assert failed["finished_at"] is not None
    assert failed["result"] is None
    assert failed["error"] == "Report generation failed"


async def test_report_queue_failure_returns_503(reports, monkeypatch):
    client, sessions = reports

    async def fail_enqueue(report_id):
        raise SendTaskError

    monkeypatch.setattr(tasks.generate_report, "kiq", fail_enqueue)
    assert (await client.post("/reports")).status_code == 503
    async with sessions() as session:
        report = (await session.scalars(select(Report))).one()
        assert report.status == ReportStatus.FAILED
        assert report.finished_at is not None
        assert report.error == "Report could not be enqueued"
