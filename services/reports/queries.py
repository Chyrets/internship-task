from decimal import Decimal

from sqlalchemy import bindparam, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession

from python_models import CurrencyEnum
from services.reports.schemas import ReportWeek

EXCHANGE_RATES_TO_USD = {
    CurrencyEnum.USD: Decimal("1"),
    CurrencyEnum.EUR: Decimal("0.9342"),
    CurrencyEnum.AUD: Decimal("0.5447"),
    CurrencyEnum.CAD: Decimal("0.6162"),
    CurrencyEnum.ARS: Decimal("0.0009"),
    CurrencyEnum.PLN: Decimal("0.2343"),
    CurrencyEnum.BTC: Decimal("100000.0"),
    CurrencyEnum.ETH: Decimal("3557.3476"),
    CurrencyEnum.DOGE: Decimal("0.3627"),
    CurrencyEnum.USDT: Decimal("0.9709"),
}

WEEKLY_REPORT = text(
    """
    WITH current_week AS (
        SELECT date_trunc('week', now() AT TIME ZONE 'UTC') AS start_at
    ),
    bounds AS (
        SELECT start_at - interval '51 weeks' AS first_week,
               start_at + interval '1 week' AS end_at
        FROM current_week
    ),
    weeks AS (
        SELECT generate_series(first_week, end_at - interval '1 week', interval '1 week') AS start_at
        FROM bounds
    ),
    registrations AS (
        SELECT date_trunc('week', u.created_at AT TIME ZONE 'UTC') AS start_at,
               count(*) AS registered_users_count
        FROM "user" AS u CROSS JOIN bounds
        WHERE u.created_at >= (first_week AT TIME ZONE 'UTC')
          AND u.created_at < (end_at AT TIME ZONE 'UTC')
        GROUP BY 1
    ),
    transactions AS (
        SELECT date_trunc('week', t.created_at AT TIME ZONE 'UTC') AS start_at,
               t.user_id, t.amount, t.status,
               t.amount * CAST((:rates ->> t.currency) AS numeric) AS usd_amount
        FROM "transaction" AS t CROSS JOIN bounds
        WHERE t.created_at >= (first_week AT TIME ZONE 'UTC')
          AND t.created_at < (end_at AT TIME ZONE 'UTC')
    ),
    totals AS (
        SELECT start_at,
               count(DISTINCT user_id) FILTER (WHERE amount > 0) AS deposit_users_count,
               sum(usd_amount) FILTER (WHERE amount > 0 AND status = 'PROCESSED') AS deposits,
               sum(-usd_amount) FILTER (WHERE amount < 0 AND status = 'PROCESSED') AS withdrawals,
               count(*) AS transactions_count,
               count(*) FILTER (WHERE status = 'PROCESSED') AS processed_count
        FROM transactions
        GROUP BY start_at
    )
    SELECT CAST(weeks.start_at AS date) AS start_date,
           CAST(weeks.start_at AS date) + 6 AS end_date,
           coalesce(registrations.registered_users_count, 0) AS registered_users_count,
           coalesce(totals.deposit_users_count, 0) AS deposit_users_count,
           coalesce(totals.deposits, 0) AS not_rollbacked_deposit_amount,
           coalesce(totals.withdrawals, 0) AS not_rollbacked_withdraw_amount,
           coalesce(totals.transactions_count, 0) AS transactions_count,
           coalesce(totals.processed_count, 0) AS not_rollbacked_transactions_count
    FROM weeks
    LEFT JOIN registrations USING (start_at)
    LEFT JOIN totals USING (start_at)
    ORDER BY weeks.start_at DESC
"""
).bindparams(bindparam("rates", type_=JSONB))


async def weekly_report(session: AsyncSession) -> list[ReportWeek]:
    rates = {currency.value: str(rate) for currency, rate in EXCHANGE_RATES_TO_USD.items()}
    rows = await session.execute(WEEKLY_REPORT, {"rates": rates})
    return [ReportWeek.model_validate(row) for row in rows.mappings()]
