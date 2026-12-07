"""Limits on what the HTTP service may spend, so cost cannot become a denial of service.

Four limits apply before a question reaches the model:

- a number of questions answered at once, beyond which new ones are refused, not queued;
- a token budget per UTC day for the whole service, the real ceiling on cost;
- each person's own usage limit, in dollars or tokens over a day, week or month, so one
  account cannot use up everyone's budget;
- a token budget per conversation, so one long conversation cannot use up the day.

A question's cost is only known when it finishes, and a run keeps going even if the browser
leaves. So each run reserves an allowance when it starts, which counts against the budgets
until the run settles with what it actually used. A run that fails keeps its reservation
against the service's day, since what it spent before failing is not known here.

What a person has spent is not kept here. It is in the application database, one row per
model call (usage.py), so it survives a restart. This ledger holds only what their running
questions are held to, and asks the caller whether that still fits their limit.

The service's own daily total lives in memory, so a restart resets it. That is recorded as a
residual risk in Documents/security.md. A conversation's own total is stored with it, so its
budget survives a restart.
"""

from __future__ import annotations

import threading
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timezone

# Held for a run until it settles. Logged questions so far used 13,000 to 45,000 tokens,
# with a median near 21,000, so this covers the costliest one seen with room to spare.
RUN_RESERVE_TOKENS = 60_000

# Conversations whose spending is remembered. Older ones are forgotten first, and a
# forgotten conversation is also gone from the conversation store, so nothing is lost.
MAX_TRACKED_CONVERSATIONS = 10_000


class LimitExceeded(RuntimeError):
    """A limit refused the question. `kind` says which, and the message says why."""

    def __init__(self, kind: str, message: str) -> None:
        super().__init__(message)
        self.kind = kind
        self.message = message


@dataclass(frozen=True)
class Reservation:
    conversation_id: str
    tokens: int
    day: date
    user_id: str | None = None
    hold_usd: float = 0.0
    """What the reserved tokens would cost on the model chosen, held against a limit in dollars."""


class SpendingLimits:
    """Thread-safe accounting of runs in progress and tokens spent."""

    def __init__(
        self,
        *,
        max_concurrent_runs: int,
        daily_token_budget: int,
        conversation_token_budget: int,
        reserve_tokens: int = RUN_RESERVE_TOKENS,
        today: Callable[[], date] = lambda: datetime.now(timezone.utc).date(),
    ) -> None:
        self.max_concurrent_runs = max_concurrent_runs
        self.daily_token_budget = daily_token_budget
        self.conversation_token_budget = conversation_token_budget
        self.reserve_tokens = reserve_tokens
        self._today = today
        self._lock = threading.Lock()
        self._day = today()
        self._spent_today = 0
        self._reserved_today = 0
        self._running = 0
        self._conversations: OrderedDict[str, int] = OrderedDict()
        """Tokens spent or reserved by each conversation."""
        self._held: dict[str, tuple[int, float]] = {}
        """Tokens and dollars held for each person's running questions."""

    @classmethod
    def from_settings(cls, settings) -> "SpendingLimits":
        return cls(
            max_concurrent_runs=settings.max_concurrent_runs,
            daily_token_budget=settings.daily_token_budget,
            conversation_token_budget=settings.conversation_token_budget,
        )

    def reserve(
        self,
        conversation_id: str,
        *,
        already_spent: int = 0,
        user_id: str | None = None,
        hold_usd: float = 0.0,
        check_user: Callable[[int, float], None] | None = None,
    ) -> Reservation:
        """Claim room for one run, or raise LimitExceeded. Every reservation must be settled.

        `already_spent` is what the conversation's stored turns used. It is the starting
        point for a conversation this ledger has not seen, such as one from before a restart.

        `check_user` decides whether the person's own limit has room. It is given what would
        be held for their running questions with this one added, in tokens and in dollars,
        and raises LimitExceeded if that, with what they have spent, is over their limit. It
        runs while this ledger is locked, so two questions sent at once cannot both be let
        through on the same room. `hold_usd` is this question's hold in dollars.
        """
        with self._lock:
            self._roll_over()
            if self._running >= self.max_concurrent_runs:
                raise LimitExceeded(
                    "too_many_runs", "The service is answering as many questions as it allows. Try again shortly."
                )
            if self._spent_today + self._reserved_today + self.reserve_tokens > self.daily_token_budget:
                raise LimitExceeded(
                    "daily_budget", "The service has used its model budget for today. It resets at midnight UTC."
                )
            held_tokens, held_usd = self._held.get(user_id, (0, 0.0)) if user_id is not None else (0, 0.0)
            held_tokens, held_usd = held_tokens + self.reserve_tokens, held_usd + hold_usd
            if user_id is not None and check_user is not None:
                check_user(held_tokens, held_usd)
            spent = self._conversations.get(conversation_id, already_spent)
            if spent + self.reserve_tokens > self.conversation_token_budget:
                raise LimitExceeded(
                    "conversation_budget", "This conversation has used its model budget. Start a new conversation."
                )
            if user_id is not None:
                self._held[user_id] = (held_tokens, held_usd)
            self._running += 1
            self._reserved_today += self.reserve_tokens
            self._conversations[conversation_id] = spent + self.reserve_tokens
            self._conversations.move_to_end(conversation_id)
            while len(self._conversations) > MAX_TRACKED_CONVERSATIONS:
                self._conversations.popitem(last=False)
            return Reservation(
                conversation_id=conversation_id,
                tokens=self.reserve_tokens,
                day=self._day,
                user_id=user_id,
                hold_usd=hold_usd,
            )

    def settle(self, reservation: Reservation, used_tokens: int | None) -> None:
        """Replace a reservation with what the run used, or keep it when that is unknown.

        The person's hold is always released: what their question spent is already recorded
        call by call, whether or not it finished.
        """
        charged = reservation.tokens if used_tokens is None else used_tokens
        with self._lock:
            self._running -= 1
            if reservation.day == self._day:
                self._reserved_today -= reservation.tokens
                self._spent_today += charged
            if reservation.user_id in self._held:
                tokens, usd = self._held[reservation.user_id]
                tokens, usd = tokens - reservation.tokens, usd - reservation.hold_usd
                if tokens <= 0:
                    del self._held[reservation.user_id]
                else:
                    self._held[reservation.user_id] = (tokens, max(0.0, usd))
            if reservation.conversation_id in self._conversations:
                self._conversations[reservation.conversation_id] += charged - reservation.tokens
            self._roll_over()

    def held_for(self, user_id: str) -> tuple[int, float]:
        """Tokens and dollars held for this person's questions that are still running."""
        with self._lock:
            return self._held.get(user_id, (0, 0.0))

    def usage(self) -> dict:
        with self._lock:
            self._roll_over()
            return {
                "day": self._day.isoformat(),
                "running": self._running,
                "max_concurrent_runs": self.max_concurrent_runs,
                "spent_today": self._spent_today,
                "reserved_today": self._reserved_today,
                "daily_token_budget": self.daily_token_budget,
            }

    def _roll_over(self) -> None:
        today = self._today()
        if today != self._day:
            # Runs still going from yesterday settle against yesterday, which is gone.
            self._day, self._spent_today, self._reserved_today = today, 0, 0
