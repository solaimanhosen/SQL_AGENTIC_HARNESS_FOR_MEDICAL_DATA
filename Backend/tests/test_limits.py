from datetime import date

import pytest

from sql_agent.limits import LimitExceeded, SpendingLimits


class Clock:
    def __init__(self):
        self.day = date(2026, 9, 28)

    def __call__(self):
        return self.day


def _limits(clock=None, **overrides):
    settings = dict(max_concurrent_runs=2, daily_token_budget=100_000, conversation_token_budget=80_000, reserve_tokens=30_000)
    settings.update(overrides)
    return SpendingLimits(today=clock or Clock(), **settings)


def _refused(limits, conversation_id="c1"):
    with pytest.raises(LimitExceeded) as caught:
        limits.reserve(conversation_id)
    return caught.value.kind


def test_a_run_reserves_then_settles_to_what_it_used():
    limits = _limits()
    reservation = limits.reserve("c1")
    assert limits.usage()["reserved_today"] == 30_000 and limits.usage()["running"] == 1
    limits.settle(reservation, 12_000)
    usage = limits.usage()
    assert (usage["spent_today"], usage["reserved_today"], usage["running"]) == (12_000, 0, 0)


def test_a_failed_run_keeps_its_reservation_because_its_cost_is_unknown():
    limits = _limits()
    limits.settle(limits.reserve("c1"), None)
    assert limits.usage()["spent_today"] == 30_000


def test_runs_beyond_the_concurrency_limit_are_refused_not_queued():
    limits = _limits()
    first, _ = limits.reserve("a"), limits.reserve("b")
    assert _refused(limits, "c") == "too_many_runs"
    limits.settle(first, 1_000)
    limits.reserve("c")


def test_runs_still_in_progress_count_against_the_daily_budget():
    limits = _limits(max_concurrent_runs=10)
    limits.reserve("a")
    limits.reserve("b")
    limits.reserve("c")
    assert _refused(limits, "d") == "daily_budget", "90,000 reserved leaves no room for another 30,000"


def test_the_daily_budget_counts_finished_runs_and_resets_at_midnight_utc():
    clock = Clock()
    limits = _limits(clock, daily_token_budget=50_000, conversation_token_budget=10**6)
    limits.settle(limits.reserve("a"), 25_000)
    assert _refused(limits, "b") == "daily_budget"
    clock.day = date(2026, 9, 29)
    limits.reserve("b")
    assert limits.usage()["day"] == "2026-09-29"


def test_a_run_from_yesterday_does_not_charge_today():
    clock = Clock()
    limits = _limits(clock)
    reservation = limits.reserve("a")
    clock.day = date(2026, 9, 29)
    limits.settle(reservation, 20_000)
    usage = limits.usage()
    assert (usage["spent_today"], usage["reserved_today"], usage["running"]) == (0, 0, 0)


def test_one_conversation_cannot_use_up_the_day():
    limits = _limits(daily_token_budget=10**6, conversation_token_budget=70_000)
    limits.settle(limits.reserve("long"), 45_000)
    assert _refused(limits, "long") == "conversation_budget", "45,000 spent plus 30,000 reserved passes 70,000"
    limits.reserve("fresh")


def test_refusals_explain_themselves():
    limits = _limits(max_concurrent_runs=1)
    limits.reserve("a")
    with pytest.raises(LimitExceeded, match="Try again shortly"):
        limits.reserve("b")


def test_a_conversation_from_before_a_restart_starts_from_what_it_had_spent():
    limits = _limits()
    assert _refused_with(limits, already_spent=60_000) == "conversation_budget"
    reservation = limits.reserve("c1", already_spent=40_000)
    limits.settle(reservation, 15_000)
    # Once the ledger knows the conversation, its own count is used, not the stored one.
    assert _refused_with(limits, already_spent=0) == "conversation_budget"


def _refused_with(limits, *, already_spent):
    with pytest.raises(LimitExceeded) as caught:
        limits.reserve("c1", already_spent=already_spent)
    return caught.value.kind


# A person's own limit. What they have spent is kept elsewhere; this ledger holds only what
# their running questions are held to, and asks whether that still fits.


def test_a_persons_running_questions_are_held_and_released_when_they_settle():
    limits = _limits(max_concurrent_runs=5, daily_token_budget=10**6, conversation_token_budget=10**6)
    seen = []
    first = limits.reserve("c1", user_id="ann", hold_usd=0.15, check_user=lambda *held: seen.append(held))
    second = limits.reserve("c2", user_id="ann", hold_usd=0.25, check_user=lambda *held: seen.append(held))
    # Each check is given the hold with its own question already added.
    assert seen == [(30_000, 0.15), (60_000, 0.4)]
    assert limits.held_for("ann") == (60_000, 0.4)
    assert limits.held_for("bo") == (0, 0.0)

    limits.settle(first, 12_000)
    assert limits.held_for("ann") == (30_000, pytest.approx(0.25))
    limits.settle(second, None)  # a failed run: its hold goes too, since its calls are already recorded
    assert limits.held_for("ann") == (0, 0.0)


def test_a_question_refused_by_the_persons_limit_holds_nothing():
    limits = _limits()

    def refuse(held_tokens, held_usd):
        raise LimitExceeded("user_budget", "You have used your limit.")

    with pytest.raises(LimitExceeded) as caught:
        limits.reserve("c1", user_id="ann", check_user=refuse)
    assert caught.value.kind == "user_budget"
    assert limits.held_for("ann") == (0, 0.0)
    assert limits.usage()["running"] == 0 and limits.usage()["reserved_today"] == 0
    limits.reserve("c1", user_id="ann")  # and the conversation was not charged for the attempt


def test_the_service_limits_are_checked_before_the_persons_own():
    limits = _limits(max_concurrent_runs=1)
    limits.reserve("c1", user_id="ann")
    asked = []
    with pytest.raises(LimitExceeded) as caught:
        limits.reserve("c2", user_id="ann", check_user=lambda *held: asked.append(held))
    assert caught.value.kind == "too_many_runs" and asked == []


def test_a_hold_outlives_midnight_until_its_question_settles():
    clock = Clock()
    limits = _limits(clock)
    reservation = limits.reserve("c1", user_id="ann", hold_usd=0.1)
    clock.day = date(2026, 9, 29)
    assert limits.held_for("ann") == (30_000, 0.1)
    limits.settle(reservation, 5_000)
    assert limits.held_for("ann") == (0, 0.0)
