from datetime import datetime, timezone

import pytest

from sql_agent.accounts import AccountStore
from sql_agent.appdb import AppDatabase
from sql_agent.models import CATALOG, call_cost, find_model
from sql_agent.usage import (
    WHOLE_QUESTION,
    InvalidLimit,
    Spend,
    Standing,
    UsageLimit,
    UsageStore,
    describe_reset,
    effective_limit,
    format_amount,
    period_end,
    period_start,
    refusal,
    standing_for,
    standing_payload,
)


def at(text):
    return datetime.fromisoformat(text).replace(tzinfo=timezone.utc)


class Clock:
    def __init__(self, text="2026-12-09T15:30:00"):
        self.now = at(text)

    def __call__(self):
        return self.now


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def store(clock):
    return UsageStore(AppDatabase(), now=clock)


def _record(store, user="ann", *, model="claude-opus-5", call=1, tokens=(1000, 100), conversation="c1", turn=1, **more):
    store.record(
        user_id=user,
        conversation_id=conversation,
        turn=turn,
        dataset="synthea",
        model=model,
        call_index=call,
        input_tokens=tokens[0],
        output_tokens=tokens[1],
        cost_usd=call_cost(model, *tokens),
        **more,
    )


# The price table.


def test_a_call_costs_its_tokens_at_the_models_prices():
    # 1,200 in and 150 out at Opus 5's $5 and $25 per million.
    assert call_cost("claude-opus-5", 1200, 150) == pytest.approx(0.00975)
    assert call_cost("claude-haiku-5-5", 1_000_000, 1_000_000) == pytest.approx(0.60)


def test_a_model_that_is_not_in_the_table_costs_nothing():
    assert call_cost("llama-local", 50_000, 2_000) == 0.0


def test_cached_input_is_priced_apart_from_the_rest():
    option = find_model("claude-opus-5")
    # Of 10,000 input tokens, 6,000 were written to the cache at 1.25 times the input price.
    assert option.cost(10_000, 0, cache_write_tokens=6_000) == pytest.approx((4_000 * 5 + 6_000 * 5 * 1.25) / 1e6)
    # A read is charged at the model's cache-read price: $0.50 per million on Opus 5.
    assert option.cost(10_000, 100, cache_read_tokens=8_000) == pytest.approx((2_000 * 5 + 8_000 * 0.5 + 100 * 25) / 1e6)
    # A model whose cache-read price is not known charges reads at the full input price.
    unpriced = type(option)(id="x", label="X", description="", input_price=4.0, output_price=20.0)
    assert unpriced.cost(10_000, 0, cache_read_tokens=8_000) == pytest.approx(10_000 * 4 / 1e6)


def test_every_model_on_offer_has_a_cache_read_price_below_its_input_price():
    from sql_agent.models import CATALOG

    for option in CATALOG:
        if option.self_hosted:
            continue  # no per-token price at all
        assert option.cache_read_price is not None, option.id
        assert 0 < option.cache_read_price <= option.input_price / 10, option.id
    # 0.05 times the input price on Opus 5.5 and Sonnet 5.5, 0.1 times on Haiku 5.5.
    assert find_model("claude-opus-5-5").cache_read_price == pytest.approx(0.20)
    assert find_model("claude-sonnet-5-5").cache_read_price == pytest.approx(0.10)
    assert find_model("claude-haiku-5-5").cache_read_price == pytest.approx(0.01)


def test_caching_never_makes_the_cached_part_larger_than_the_input():
    option = find_model("claude-opus-5")
    # More cached tokens are claimed than were sent: only 1,000 can have been read.
    assert option.cost(1_000, 0, cache_read_tokens=5_000, cache_write_tokens=5_000) == pytest.approx(1_000 * 0.5 / 1e6)


def test_every_model_on_offer_has_a_price():
    assert all(option.input_price > 0 and option.output_price > 0 for option in CATALOG if not option.self_hosted)


def test_a_self_hosted_model_costs_nothing_per_token_but_its_tokens_still_count():
    assert call_cost("qwen3.8-27b-local", 20_000, 3_000) == 0.0
    assert call_cost("glm-4.7-flash-local", 20_000, 3_000, cache_read_tokens=5_000) == 0.0


# Limits and periods.


@pytest.mark.parametrize(
    "unit,amount,period",
    [
        ("euros", 5, "month"),
        ("usd", 5, "year"),
        ("usd", 0, "month"),
        ("usd", 0.001, "day"),
        ("usd", 1_000_000, "month"),
        ("tokens", 999, "day"),
        ("tokens", 1500.5, "day"),
        ("tokens", -5, "day"),
        ("usd", True, "day"),
        ("usd", "5", "day"),
    ],
)
def test_a_limit_must_make_sense(unit, amount, period):
    with pytest.raises(InvalidLimit):
        UsageLimit(unit, amount, period)


def test_a_limit_reads_the_way_people_say_it():
    assert UsageLimit("usd", 5, "month").describe() == "$5.00 per month"
    assert UsageLimit("tokens", 1_000_000, "day").describe() == "1,000,000 tokens per day"
    assert UsageLimit("tokens", 250000.0, "week").as_dict() == {"unit": "tokens", "amount": 250000, "period": "week"}
    assert format_amount(0.0042, "usd") == "$0.0042" and format_amount(0, "usd") == "$0.00"


@pytest.mark.parametrize(
    "period,now,start,end",
    [
        ("day", "2026-12-09T15:30:00", "2026-12-09T00:00:00", "2026-12-10T00:00:00"),
        ("day", "2026-12-31T23:59:59", "2026-12-31T00:00:00", "2027-01-01T00:00:00"),
        # 9 December 2026 is a Wednesday; a week starts on Monday.
        ("week", "2026-12-09T15:30:00", "2026-12-07T00:00:00", "2026-12-14T00:00:00"),
        ("week", "2026-12-07T00:00:00", "2026-12-07T00:00:00", "2026-12-14T00:00:00"),
        ("week", "2026-12-13T23:59:59", "2026-12-07T00:00:00", "2026-12-14T00:00:00"),
        ("week", "2026-12-31T12:00:00", "2026-12-28T00:00:00", "2027-01-04T00:00:00"),
        ("month", "2026-12-09T15:30:00", "2026-12-01T00:00:00", "2027-01-01T00:00:00"),
        ("month", "2026-01-31T23:00:00", "2026-01-01T00:00:00", "2026-02-01T00:00:00"),
        ("month", "2028-02-29T10:00:00", "2028-02-01T00:00:00", "2028-03-01T00:00:00"),
    ],
)
def test_periods_are_calendar_periods_in_utc(period, now, start, end):
    assert period_start(period, at(now)) == at(start)
    assert period_end(period, at(now)) == at(end)


def test_a_time_in_another_zone_is_placed_by_its_utc_day():
    from datetime import timedelta

    late = datetime(2026, 12, 9, 22, 0, tzinfo=timezone(timedelta(hours=-6)))  # 04:00 UTC on the 10th
    assert period_start("day", late) == at("2026-12-10T00:00:00")


def test_a_reset_is_named_by_its_date():
    assert describe_reset(at("2027-01-01T00:00:00")) == "1 January 2027 at 00:00 UTC"


# The store.


def test_spending_is_counted_from_the_start_of_the_period(store, clock):
    clock.now = at("2026-12-08T23:59:00")
    _record(store, tokens=(5000, 500))
    clock.now = at("2026-12-09T00:00:00")
    _record(store, tokens=(1000, 100))
    _record(store, call=2, tokens=(2000, 50))
    _record(store, "bo", tokens=(70, 7))

    today = store.spent("ann", since=at("2026-12-09T00:00:00"))
    assert (today.input_tokens, today.output_tokens, today.tokens, today.questions) == (3000, 150, 3150, 1)
    assert today.cost_usd == pytest.approx((3000 * 5 + 150 * 25) / 1e6)
    week = store.spent("ann", since=at("2026-12-07T00:00:00"))
    assert (week.tokens, week.questions) == (8650, 2)
    assert store.spent("nobody", since=at("2026-01-01T00:00:00")) == Spend()


def test_a_question_is_counted_once_however_many_calls_it_made(store):
    for call in (1, 2, 3):
        _record(store, call=call)
    _record(store, call=WHOLE_QUESTION, conversation="c2")
    assert store.spent("ann", since=at("2026-12-01T00:00:00")).questions == 2


def test_usage_is_grouped_by_the_model_that_served_it_dearest_first(store):
    _record(store, model="claude-haiku-5-5", tokens=(9000, 900))
    _record(store, model="claude-opus-5", tokens=(1000, 100), conversation="c2")
    _record(store, model="llama-local", tokens=(500, 50), conversation="c3")
    rows = store.by_model("ann", since=at("2026-12-01T00:00:00"))
    assert [row["model"] for row in rows] == ["claude-opus-5", "claude-haiku-5-5", "llama-local"]
    assert rows[2]["spend"].cost_usd == 0 and rows[2]["spend"].tokens == 550


def test_everyones_usage_is_grouped_by_person_including_nobody(store):
    _record(store, "ann")
    _record(store, "bo", tokens=(10, 1))
    _record(store, None, tokens=(7, 7))
    by_user = store.by_user(since=at("2026-12-01T00:00:00"))
    assert {user: spend.tokens for user, spend in by_user.items()} == {"ann": 1100, "bo": 11, None: 14}


def test_a_questions_calls_take_its_outcome_and_a_retry_keeps_the_first_attempts(store):
    _record(store, call=1)
    _record(store, call=2)
    store.close_question("c1", 1, "failed")
    # Nothing was stored for the failed attempt, so the retry is question 1 again.
    _record(store, call=1)
    store.close_question("c1", 1, "answered")
    outcomes = [row[0] for row in store._db.execute("SELECT outcome FROM usage_events ORDER BY id")]
    assert outcomes == ["failed", "failed", "answered"]


def test_the_default_limit_is_kept_with_the_settings_and_can_be_cleared(store):
    assert store.default_limit() is None
    store.set_default_limit(UsageLimit("usd", 5, "month"))
    assert store.default_limit() == UsageLimit("usd", 5, "month")
    store.set_default_limit(UsageLimit("tokens", 200_000, "week"))
    assert UsageStore(store.database).default_limit() == UsageLimit("tokens", 200_000, "week")
    store.set_default_limit(None)
    assert store.default_limit() is None


def test_a_default_that_cannot_be_read_falls_back_to_the_settings(store):
    store._db.execute("INSERT INTO app_settings (key, value) VALUES ('usage_limit_default', '{\"unit\": \"gold\"}')")
    assert store.default_limit() is None
    assert effective_limit(None, store.default_limit(), 1_000_000) == (UsageLimit("tokens", 1_000_000, "day"), False)


def test_a_persons_own_limit_comes_before_the_default_and_the_default_before_the_settings():
    own, default = UsageLimit("usd", 2, "week"), UsageLimit("usd", 5, "month")
    assert effective_limit(own, default, 1_000_000) == (own, True)
    assert effective_limit(None, default, 1_000_000) == (default, False)
    assert effective_limit(None, None, 1_000_000) == (UsageLimit("tokens", 1_000_000, "day"), False)


def test_a_limit_is_kept_with_the_account_and_can_be_handed_back():
    accounts = AccountStore(AppDatabase())
    ann = accounts.create_user("ann@example.org", password="a long enough password")
    assert ann.limit is None
    assert accounts.set_limit(ann.id, UsageLimit("usd", 2.5, "week")).limit == UsageLimit("usd", 2.5, "week")
    assert accounts.find_by_email("ann@example.org").limit == UsageLimit("usd", 2.5, "week")
    assert accounts.set_limit(ann.id, None).limit is None


# Where a person stands, and why a question is refused.


def test_a_standing_counts_this_period_only_and_adds_what_is_held(store, clock):
    clock.now = at("2026-11-30T12:00:00")
    _record(store, tokens=(90_000, 0))
    clock.now = at("2026-12-09T15:30:00")
    _record(store, tokens=(1200, 150))
    standing = standing_for(store, UsageLimit("usd", 5, "month"), "ann", fallback_daily_tokens=1_000_000, held=(60_000, 0.3))
    assert (standing.personal, standing.period_start, standing.resets_at) == (True, at("2026-12-01T00:00:00"), at("2027-01-01T00:00:00"))
    assert standing.used == pytest.approx(0.00975 + 0.3) and standing.remaining == pytest.approx(5 - 0.30975)
    assert standing_payload(standing) == {
        "limit": {"unit": "usd", "amount": 5, "period": "month"},
        "personal_limit": True,
        "period_start": "2026-12-01T00:00:00+00:00",
        "resets_at": "2027-01-01T00:00:00+00:00",
        "used_tokens": 1350,
        "used_cost_usd": 0.00975,
        "held_tokens": 60_000,
        "held_cost_usd": 0.3,
        "used": 0.30975,
        "remaining": 4.69025,
    }


def _standing(limit, spend, held=(0, 0.0)):
    return Standing(limit, True, at("2026-12-01T00:00:00"), at("2027-01-01T00:00:00"), spend, *held)


def test_a_question_starts_while_the_limit_has_room_for_its_hold():
    limit = UsageLimit("tokens", 100_000, "month")
    assert refusal(_standing(limit, Spend(40_000, 0), (60_000, 0.0)), hold=60_000) is None
    assert refusal(_standing(limit, Spend(40_001, 0), (60_000, 0.0)), hold=60_000) is not None


def test_a_used_up_limit_says_so_with_the_limit_and_the_reset():
    limit = UsageLimit("usd", 5, "month")
    message = refusal(_standing(limit, Spend(0, 0, 5.02), (60_000, 0.3)), hold=0.3)
    assert message == "You have used your limit of $5.00 per month. It resets on 1 January 2027 at 00:00 UTC."


def test_too_little_room_says_what_is_left_and_what_a_question_needs():
    limit = UsageLimit("usd", 5, "month")
    message = refusal(_standing(limit, Spend(0, 0, 4.9), (60_000, 0.3)), hold=0.3)
    assert message == (
        "You have $0.10 left of your limit of $5.00 per month, and a question on this model needs $0.30 of room "
        "to start. A cheaper model needs less. It resets on 1 January 2027 at 00:00 UTC."
    )
    tokens = UsageLimit("tokens", 100_000, "day")
    message = refusal(_standing(tokens, Spend(50_000, 0), (60_000, 0.0)), hold=60_000)
    assert "You have 50,000 tokens left" in message and "needs 60,000 tokens of room" in message
    assert "cheaper" not in message


def test_room_taken_by_another_running_question_is_named():
    limit = UsageLimit("tokens", 100_000, "day")
    message = refusal(_standing(limit, Spend(0, 0), (120_000, 0.0)), hold=60_000)
    assert "You have 40,000 tokens left of your limit of 100,000 tokens per day while your other question is running" in message
