"""Usage counters per user and UTC day. Display only: nothing here enforces a quota."""

import logging
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from math import ceil

from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import UsageRecord, User
from app.db.session import user_session
from app.services import instance_settings

logger = logging.getLogger(__name__)

CHAT_REQUESTS = "chat_requests"
INPUT_TOKENS = "input_tokens"
OUTPUT_TOKENS = "output_tokens"
TRANSCRIPTION_SECONDS = "transcription_seconds"
EMBEDDING_CHUNKS = "embedding_chunks"
MCP_CALLS = "mcp_calls"

METRICS = (CHAT_REQUESTS, INPUT_TOKENS, OUTPUT_TOKENS, TRANSCRIPTION_SECONDS, EMBEDDING_CHUNKS, MCP_CALLS)
MAX_DAYS = 90
DEFAULT_DAYS = 30


class QuotaExceeded(Exception):
    def __init__(self, retry_after: int) -> None:
        self.retry_after = retry_after
        super().__init__("QUOTA_EXCEEDED")


def _month_start(now: datetime) -> date:
    return date(now.year, now.month, 1)


def _next_month(now: datetime) -> datetime:
    return datetime(now.year + (now.month == 12), now.month % 12 + 1, 1, tzinfo=UTC)


async def monthly_amounts(
    session: AsyncSession, user_id: str, now: datetime | None = None
) -> tuple[int, int]:
    current = (now or datetime.now(UTC)).astimezone(UTC)
    rows = (await session.execute(
        select(UsageRecord.metric, UsageRecord.quantity).where(
            UsageRecord.user_id == user_id, UsageRecord.day >= _month_start(current),
            UsageRecord.day <= current.date(),
            UsageRecord.metric.in_((INPUT_TOKENS, OUTPUT_TOKENS, TRANSCRIPTION_SECONDS)),
        )
    )).all()
    totals = {INPUT_TOKENS: 0, OUTPUT_TOKENS: 0, TRANSCRIPTION_SECONDS: 0}
    for metric, quantity in rows:
        totals[metric] += quantity
    return totals[INPUT_TOKENS] + totals[OUTPUT_TOKENS], totals[TRANSCRIPTION_SECONDS]


async def quota_status(
    session: AsyncSession, user_id: str, now: datetime | None = None
) -> dict[str, int | None]:
    quotas = await instance_settings.get_quotas(session)
    tokens, seconds = await monthly_amounts(session, user_id, now)
    return {
        "monthly_token_limit": quotas.monthly_token_limit,
        "monthly_tokens_used": tokens,
        "monthly_transcription_minutes": quotas.monthly_transcription_minutes,
        "monthly_transcription_minutes_used": round(seconds / 60, 1),
    }


async def enforce_quota(
    session: AsyncSession, user_id: str, metric: str, now: datetime | None = None,
    *, quota_required: bool = True,
) -> None:
    if not quota_required:
        return
    current = (now or datetime.now(UTC)).astimezone(UTC)
    quotas = await instance_settings.get_quotas(session)
    limit = quotas.monthly_token_limit if metric == "tokens" else quotas.monthly_transcription_minutes
    if limit is None:
        return
    tokens, seconds = await monthly_amounts(session, user_id, current)
    used = tokens if metric == "tokens" else seconds / 60
    if limit is not None and used >= limit:
        raise QuotaExceeded(max(1, ceil((_next_month(current) - current).total_seconds())))


async def enforce_user_quota(user_id: str, metric: str, *, quota_required: bool = True) -> None:
    if not quota_required:
        return
    async with user_session(user_id) as session:
        await enforce_quota(session, user_id, metric)


async def add(session: AsyncSession, user_id: str, amounts: dict[str, int], day: date | None = None) -> None:
    """Increment counters in the caller's transaction. Zero amounts are skipped."""
    today = day or datetime.now(UTC).date()
    for metric, quantity in amounts.items():
        if metric not in METRICS:
            raise ValueError(f"Unknown usage metric: {metric}")
        if quantity <= 0:
            continue
        statement = insert(UsageRecord).values(user_id=user_id, day=today, metric=metric, quantity=quantity)
        await session.execute(statement.on_conflict_do_update(
            constraint="uq_usage_records_user_day_metric",
            set_={"quantity": UsageRecord.quantity + statement.excluded.quantity, "updated_at": datetime.now(UTC)},
        ))


async def record(user_id: str, **amounts: int) -> None:
    """Own-transaction variant for call sites that have no open session. A counter failure
    must never break the feature being counted, so errors are logged and swallowed."""
    try:
        async with user_session(user_id) as session:
            await add(session, user_id, amounts)
    except Exception:
        logger.warning("Could not record usage", extra={"user_id": user_id})


@dataclass(frozen=True)
class UsageDay:
    day: date
    amounts: dict[str, int]


@dataclass(frozen=True)
class UsageSummary:
    start: date
    end: date
    totals: dict[str, int]
    days: list[UsageDay]


async def summary(
    session: AsyncSession, user: User, days: int = DEFAULT_DAYS, today: date | None = None
) -> UsageSummary:
    """Totals and per-day amounts for the last `days` days including today, newest day first."""
    days = max(1, min(days, MAX_DAYS))
    end = today or datetime.now(UTC).date()
    start = end - timedelta(days=days - 1)
    rows = (await session.scalars(
        select(UsageRecord)
        .where(UsageRecord.user_id == user.id, UsageRecord.day >= start, UsageRecord.day <= end)
        .order_by(UsageRecord.day.desc())
    )).all()
    totals = dict.fromkeys(METRICS, 0)
    by_day: dict[date, dict[str, int]] = {}
    for row in rows:
        totals[row.metric] += row.quantity
        by_day.setdefault(row.day, dict.fromkeys(METRICS, 0))[row.metric] = row.quantity
    return UsageSummary(start, end, totals, [UsageDay(d, by_day[d]) for d in sorted(by_day, reverse=True)])


async def admin_summary(
    session: AsyncSession, admin_user: User, *, days: int, after_email: str | None, limit: int
) -> list[dict[str, object]]:
    """List aggregate counters across users through the reviewed admin-only database function."""
    if not admin_user.is_superuser or not admin_user.is_active:
        raise PermissionError("ADMIN_REQUIRED")
    result = await session.execute(
        text("SELECT * FROM admin_list_usage(:days, :after_email, :row_limit)"),
        {"days": days, "after_email": after_email, "row_limit": limit},
    )
    return [dict(row) for row in result.mappings()]
