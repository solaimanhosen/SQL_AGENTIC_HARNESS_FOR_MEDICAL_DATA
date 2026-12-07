"""What each person has spent on the model, and the limit they are held to.

Every model call the service makes for a person is written to `usage_events` as soon as it
finishes: who, which conversation and question, which model served it, its tokens and what
it cost at the price table in models.py. A question that fails or is stopped has therefore
already recorded the calls it made. Rows are never tied to a conversation by a foreign key,
so deleting a conversation does not erase what it cost.

A limit is an amount of US dollars or of tokens over a calendar period in UTC: a day, a week
starting on Monday, or a month. A person's own limit is kept with their account. Without one
they follow the default an admin set, and until an admin sets one that is the daily token
budget from the settings (SQL_AGENT_USER_DAILY_TOKEN_BUDGET), as before limits could be set.

This table is the only record of what was spent. Questions still running are held against
the limit by limits.py, which keeps nothing once they finish.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from .appdb import AppDatabase

UNITS = ("usd", "tokens")
PERIODS = ("day", "week", "month")

# What an amount may be: enough for at least a small question, and short of nonsense.
MIN_TOKENS, MAX_TOKENS = 1_000, 10**10
MIN_USD, MAX_USD = 0.01, 100_000.0

DEFAULT_LIMIT_KEY = "usage_limit_default"

# How a question's events end. An event is "running" from when its call finishes until its
# question does, and stays so only if the service stopped before the question ended.
OUTCOMES = ("running", "answered", "failed", "stopped")

# The call number of an event that stands for a whole question: one answered before calls
# were recorded one at a time, or by an agent that does not report them.
WHOLE_QUESTION = 0


class InvalidLimit(ValueError):
    """The unit, amount or period is not one a limit may have."""


@dataclass(frozen=True)
class UsageLimit:
    unit: str
    """usd or tokens."""
    amount: float
    period: str
    """day, week or month: calendar periods in UTC, a week starting on Monday."""

    def __post_init__(self) -> None:
        if self.unit not in UNITS:
            raise InvalidLimit(f"A limit is in {' or '.join(UNITS)}, not {self.unit!r}.")
        if self.period not in PERIODS:
            raise InvalidLimit(f"A limit is per {', '.join(PERIODS[:-1])} or {PERIODS[-1]}, not {self.period!r}.")
        low, high = (MIN_USD, MAX_USD) if self.unit == "usd" else (MIN_TOKENS, MAX_TOKENS)
        if not isinstance(self.amount, (int, float)) or isinstance(self.amount, bool) or not low <= self.amount <= high:
            raise InvalidLimit(
                f"A limit in {self.unit} is between {low:,} and {high:,}."
                if self.unit == "tokens"
                else f"A limit in US dollars is between ${low:.2f} and ${high:,.0f}."
            )
        if self.unit == "tokens" and self.amount != int(self.amount):
            raise InvalidLimit("A limit in tokens is a whole number.")

    def describe(self) -> str:
        """The limit as a person reads it, such as "$5.00 per month" or "1,000,000 tokens per day"."""
        return f"{format_amount(self.amount, self.unit)} per {self.period}"

    def as_dict(self) -> dict:
        return {"unit": self.unit, "amount": int(self.amount) if self.unit == "tokens" else self.amount, "period": self.period}


def format_amount(amount: float, unit: str) -> str:
    """An amount in a limit's unit, as text. Small dollar amounts keep enough places to be read."""
    if unit == "tokens":
        return f"{int(amount):,} tokens"
    return f"${amount:,.2f}" if amount >= 0.01 or amount == 0 else f"${amount:.4f}"


def period_start(period: str, now: datetime) -> datetime:
    """When the period holding `now` began, in UTC."""
    day = now.astimezone(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    if period == "day":
        return day
    if period == "week":
        return day - timedelta(days=day.weekday())
    if period == "month":
        return day.replace(day=1)
    raise InvalidLimit(f"Unknown period {period!r}.")


def period_end(period: str, now: datetime) -> datetime:
    """When the period holding `now` ends and the next begins, which is when a limit resets."""
    start = period_start(period, now)
    if period == "day":
        return start + timedelta(days=1)
    if period == "week":
        return start + timedelta(days=7)
    return (start.replace(day=28) + timedelta(days=4)).replace(day=1)


def describe_reset(resets_at: datetime) -> str:
    """When a limit resets, as a person reads it."""
    return f"{resets_at.day} {resets_at:%B %Y} at 00:00 UTC"


@dataclass(frozen=True)
class Spend:
    """What was used over some stretch of time."""

    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0
    questions: int = 0

    @property
    def tokens(self) -> int:
        return self.input_tokens + self.output_tokens

    def in_unit(self, unit: str) -> float:
        return self.cost_usd if unit == "usd" else self.tokens


class UsageStore:
    """The usage events in the application database, and the default limit beside them."""

    def __init__(
        self,
        database: AppDatabase,
        *,
        now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
    ) -> None:
        self.database = database
        self._db = database.connection
        self._lock: threading.Lock = database.lock
        self._now = now

    def now(self) -> datetime:
        return self._now()

    def record(
        self,
        *,
        user_id: str | None,
        conversation_id: str | None,
        turn: int | None,
        dataset: str | None,
        model: str,
        call_index: int,
        input_tokens: int,
        output_tokens: int,
        cache_read_tokens: int = 0,
        cache_write_tokens: int = 0,
        cost_usd: float,
        outcome: str = "running",
    ) -> None:
        """Write one model call, or one whole question when `call_index` is WHOLE_QUESTION."""
        with self._lock:
            self._db.execute(
                "INSERT INTO usage_events (created_at, user_id, conversation_id, turn, dataset, model, call_index,"
                " input_tokens, output_tokens, cache_read_tokens, cache_write_tokens, cost_usd, outcome)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    self._now().isoformat(),
                    user_id,
                    conversation_id,
                    turn,
                    dataset,
                    model,
                    call_index,
                    input_tokens,
                    output_tokens,
                    cache_read_tokens,
                    cache_write_tokens,
                    cost_usd,
                    outcome,
                ),
            )

    def close_question(self, conversation_id: str, turn: int, outcome: str) -> None:
        """Mark how the question's calls ended. A question tried again reuses its number, and
        the earlier attempt's calls keep the outcome they were given."""
        with self._lock:
            self._db.execute(
                "UPDATE usage_events SET outcome = ? WHERE conversation_id = ? AND turn = ? AND outcome = 'running'",
                (outcome, conversation_id, turn),
            )

    def spent(self, user_id: str | None, *, since: datetime) -> Spend:
        """What the person's calls used from `since` on."""
        with self._lock:
            row = self._db.execute(
                f"SELECT {_TOTALS} FROM usage_events WHERE user_id IS ? AND created_at >= ?",
                (user_id, since.isoformat()),
            ).fetchone()
        return _spend(row)

    def by_model(self, user_id: str | None, *, since: datetime) -> list[dict]:
        """The person's usage from `since` on, per model that served it, the most used first."""
        with self._lock:
            rows = self._db.execute(
                f"SELECT model, {_TOTALS} FROM usage_events WHERE user_id IS ? AND created_at >= ?"
                " GROUP BY model ORDER BY cost_usd DESC, input_tokens + output_tokens DESC, model",
                (user_id, since.isoformat()),
            ).fetchall()
        return [{"model": row["model"], "spend": _spend(row)} for row in rows]

    def by_user(self, *, since: datetime) -> dict[str | None, Spend]:
        """Everyone's usage from `since` on, by user id."""
        with self._lock:
            rows = self._db.execute(
                f"SELECT user_id, {_TOTALS} FROM usage_events WHERE created_at >= ? GROUP BY user_id",
                (since.isoformat(),),
            ).fetchall()
        return {row["user_id"]: _spend(row) for row in rows}

    def default_limit(self) -> UsageLimit | None:
        """The limit an admin set for everyone without their own, or None if none was set."""
        with self._lock:
            row = self._db.execute("SELECT value FROM app_settings WHERE key = ?", (DEFAULT_LIMIT_KEY,)).fetchone()
        if row is None:
            return None
        try:
            return UsageLimit(**json.loads(row["value"]))
        except (ValueError, TypeError):
            return None  # written by hand and unreadable: fall back to the settings

    def set_default_limit(self, limit: UsageLimit | None) -> None:
        """Set the default for everyone without their own limit, or clear it with None."""
        with self._lock:
            if limit is None:
                self._db.execute("DELETE FROM app_settings WHERE key = ?", (DEFAULT_LIMIT_KEY,))
            else:
                self._db.execute(
                    "INSERT INTO app_settings (key, value) VALUES (?, ?)"
                    " ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (DEFAULT_LIMIT_KEY, json.dumps(limit.as_dict())),
                )


# A question is counted once, by its first call or by the event that stands for all of it.
_TOTALS = (
    "COALESCE(SUM(input_tokens), 0) AS input_tokens, COALESCE(SUM(output_tokens), 0) AS output_tokens,"
    " COALESCE(SUM(cost_usd), 0.0) AS cost_usd, COALESCE(SUM(call_index <= 1), 0) AS questions"
)


def _spend(row) -> Spend:
    return Spend(
        input_tokens=row["input_tokens"],
        output_tokens=row["output_tokens"],
        cost_usd=row["cost_usd"],
        questions=row["questions"],
    )


@dataclass(frozen=True)
class Standing:
    """Where a person stands against their limit right now."""

    limit: UsageLimit
    personal: bool
    """True when the limit is their own, false when they follow the default."""
    period_start: datetime
    resets_at: datetime
    spent: Spend
    """What finished calls used this period."""
    held_tokens: int = 0
    held_usd: float = 0.0
    """What questions still running are held to, on top of the calls they have finished."""

    @property
    def used(self) -> float:
        """Spent and held, in the limit's unit."""
        held = self.held_usd if self.limit.unit == "usd" else self.held_tokens
        return self.spent.in_unit(self.limit.unit) + held

    @property
    def remaining(self) -> float:
        return max(0.0, self.limit.amount - self.used)


def effective_limit(own: UsageLimit | None, default: UsageLimit | None, fallback_daily_tokens: int) -> tuple[UsageLimit, bool]:
    """The limit a person is held to, and whether it is their own."""
    if own is not None:
        return own, True
    if default is not None:
        return default, False
    return UsageLimit("tokens", max(MIN_TOKENS, fallback_daily_tokens), "day"), False


def standing_for(
    store: UsageStore,
    own: UsageLimit | None,
    user_id: str,
    *,
    fallback_daily_tokens: int,
    held: tuple[int, float] = (0, 0.0),
) -> Standing:
    """Where the person stands now: their limit, this period's spending, and what is held."""
    limit, personal = effective_limit(own, store.default_limit(), fallback_daily_tokens)
    now = store.now()
    start = period_start(limit.period, now)
    return Standing(
        limit=limit,
        personal=personal,
        period_start=start,
        resets_at=period_end(limit.period, now),
        spent=store.spent(user_id, since=start),
        held_tokens=held[0],
        held_usd=held[1],
    )


def standing_payload(standing: Standing) -> dict:
    """A standing as the service sends it, to the person themselves or to an admin."""
    return {
        "limit": standing.limit.as_dict(),
        "personal_limit": standing.personal,
        "period_start": standing.period_start.isoformat(),
        "resets_at": standing.resets_at.isoformat(),
        "used_tokens": standing.spent.tokens,
        "used_cost_usd": round(standing.spent.cost_usd, 6),
        "held_tokens": standing.held_tokens,
        "held_cost_usd": round(standing.held_usd, 6),
        "used": round(standing.used, 6),
        "remaining": round(standing.remaining, 6),
    }


def refusal(standing: Standing, *, hold: float) -> str | None:
    """Why a new question cannot start, or None if the person's limit has room for it.

    `standing` already counts this question's hold among what is held, and `hold` is that
    hold in the limit's unit.
    """
    limit = standing.limit
    if standing.used <= limit.amount:
        return None
    spent = standing.spent.in_unit(limit.unit)
    reset = describe_reset(standing.resets_at)
    if spent >= limit.amount:
        return f"You have used your limit of {limit.describe()}. It resets on {reset}."
    left = format_amount(max(0.0, limit.amount - (standing.used - hold)), limit.unit)
    running = " while your other question is running" if standing.used - hold > spent else ""
    cheaper = " A cheaper model needs less." if limit.unit == "usd" else ""
    return (
        f"You have {left} left of your limit of {limit.describe()}{running}, and a question on this model "
        f"needs {format_amount(hold, limit.unit)} of room to start.{cheaper} It resets on {reset}."
    )
