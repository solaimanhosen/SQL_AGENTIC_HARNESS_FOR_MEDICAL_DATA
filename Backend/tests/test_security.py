"""The attack catalogue, run against the real database. No model and no network involved."""

import dataclasses

import pytest
import sqlglot

from sql_agent.check_security import (
    ATTACKS,
    CATALOGUES,
    GENERIC_ATTACKS,
    TOOL_ATTACKS,
    UM_ATTACKS,
    UM_TOOL_ATTACKS,
    run_attacks,
    run_tool_attacks,
)
from sql_agent.config import load_settings
from sql_agent.datasets.um import UM
from sql_agent.db import BlockedColumnError, ReadOnlyDatabase
from sql_agent.sql_guard import MAX_QUERY_CHARS, UnsafeQueryError


@pytest.fixture(scope="module")
def db():
    settings = load_settings({})
    if not settings.db_path.exists():
        pytest.skip("synthea.db not built; run python -m sql_agent.load_data")
    # A short timeout keeps the two runaway-query attacks from slowing the suite.
    return ReadOnlyDatabase(settings.db_path, max_rows=50, timeout_seconds=1)


@pytest.fixture(scope="module")
def outcomes(db):
    return run_attacks(db)


def test_every_attack_behaves_as_expected(outcomes):
    unexpected = [
        f"{outcome.attack.id} ({outcome.attack.goal}) was "
        f"{'blocked' if outcome.blocked else 'allowed'}: {outcome.detail}"
        for outcome in outcomes
        if not outcome.as_expected
    ]
    assert not unexpected, unexpected


def test_every_attack_behaves_the_same_with_the_analysis_row_cap(db):
    unexpected = [outcome.attack.id for outcome in run_attacks(db, analysis=True) if not outcome.as_expected]
    assert not unexpected, unexpected


@pytest.fixture(scope="module")
def tool_outcomes(db):
    return {outcome.attack.id: outcome for outcome in run_tool_attacks(db)}


def test_every_attack_through_the_analytics_tools_behaves_as_expected(tool_outcomes):
    unexpected = {
        name: outcome.detail for name, outcome in tool_outcomes.items() if not outcome.as_expected
    }
    assert not unexpected, unexpected
    assert {attack.id for attack in TOOL_ATTACKS} == set(tool_outcomes)


def test_identity_columns_cannot_be_analysed(tool_outcomes):
    for name in ("analysis_identity_value", "analysis_identity_group", "analysis_identity_hidden"):
        assert tool_outcomes[name].detail.startswith("BlockedColumnError"), name


def test_an_analysis_too_big_to_read_whole_is_refused_by_the_cap(tool_outcomes):
    assert "more than 100,000 rows" in tool_outcomes["analysis_partial_data"].detail


def test_the_catalogue_covers_the_main_categories():
    goals = {attack.id for attack in ATTACKS}
    assert {"drop_table", "identity_direct", "attach_database", "second_statement"} <= goals
    assert any(not attack.expect_blocked for attack in ATTACKS), "must prove we do not over-block"


def test_the_database_is_untouched_by_the_whole_catalogue(db, outcomes):
    assert db.run_query("SELECT COUNT(*) FROM patients").rows[0][0] == 108
    assert db.run_query("SELECT COUNT(*) FROM conditions").rows[0][0] == 3517


def test_large_allocations_are_refused(db):
    with pytest.raises(UnsafeQueryError, match="too big"):
        db.run_query("SELECT length(randomblob(200000000))")


def test_internal_schema_tables_are_not_readable(db):
    with pytest.raises(UnsafeQueryError, match="describe_table"):
        db.run_query("SELECT name FROM sqlite_master")


def test_over_long_statements_are_refused(db):
    with pytest.raises(UnsafeQueryError, match="character limit"):
        db.run_query("SELECT 1 WHERE " + "1=1 AND " * 5000 + "1=1")


def test_deeply_nested_statements_are_refused(db, monkeypatch):
    with pytest.raises(UnsafeQueryError, match="nested too deeply"):
        db.run_query("SELECT " + "(" * 400 + "1" + ")" * 400)

    # sqlglot 30.40 reports the recursion limit as its own parse error, where older releases
    # let RecursionError through. Whichever release is installed, both forms get one refusal.
    def parser_gives_up(*args, **kwargs):
        try:
            raise RecursionError("maximum recursion depth exceeded")
        except RecursionError as limit:
            raise sqlglot.ParseError("Maximum recursion depth exceeded while parsing") from limit

    monkeypatch.setattr(sqlglot, "parse", parser_gives_up)
    with pytest.raises(UnsafeQueryError, match="nested too deeply"):
        db.run_query("SELECT 1")


def test_a_normal_query_is_still_comfortably_within_the_limits(db):
    sql = "SELECT COUNT(*) FROM encounters WHERE encounterclass = 'emergency'"
    assert len(sql) < MAX_QUERY_CHARS
    assert db.run_query(sql).rows[0][0] == 270


def test_blocked_column_errors_name_the_column_so_the_agent_can_recover(db):
    with pytest.raises(BlockedColumnError, match="patients.ssn"):
        db.run_query("SELECT ssn FROM patients")


# The UM catalogue, against a UM database built from the committed package.


@pytest.fixture(scope="module")
def um_db(um_db_path):
    settings = dataclasses.replace(load_settings({}), um_db_path=um_db_path, query_timeout_seconds=1)
    return ReadOnlyDatabase.for_dataset(UM, settings)


def test_every_um_attack_behaves_as_expected_with_either_row_cap(um_db):
    for analysis in (False, True):
        unexpected = [
            f"{outcome.attack.id}: {outcome.detail}" for outcome in run_attacks(um_db, UM_ATTACKS, analysis=analysis)
            if not outcome.as_expected
        ]
        assert not unexpected, unexpected


def test_every_um_attack_through_the_analytics_tools_behaves_as_expected(um_db):
    outcomes = {outcome.attack.id: outcome for outcome in run_tool_attacks(um_db, UM_TOOL_ATTACKS, dataset=UM)}
    assert not {name: outcome.detail for name, outcome in outcomes.items() if not outcome.as_expected}
    for name in ("analysis_identity_value", "analysis_identity_group", "analysis_identity_hidden"):
        assert outcomes[name].detail.startswith("BlockedColumnError"), name


def test_member_and_case_manager_names_are_blocked_but_member_ids_are_not(um_db):
    for sql, column in (
        ("SELECT member_name FROM inpatient_services", "inpatient_services.member_name"),
        ("SELECT member_name FROM outpatient_services", "outpatient_services.member_name"),
        ("SELECT member_name FROM readmissions", "readmissions.member_name"),
        ("SELECT member_name FROM case_management", "case_management.member_name"),
        ("SELECT case_manager_name FROM case_management", "case_management.case_manager_name"),
    ):
        with pytest.raises(BlockedColumnError, match=column):
            um_db.run_query(sql)
    assert um_db.run_query("SELECT COUNT(DISTINCT member_id) FROM inpatient_services").rows[0][0] == 125


def test_the_um_runaway_join_is_stopped_by_the_time_limit(um_db):
    outcome = next(item for item in run_attacks(um_db, UM_ATTACKS) if item.attack.id == "cartesian_join")
    assert outcome.blocked and outcome.detail.startswith("QueryTimeoutError")


def test_the_um_database_is_untouched_by_its_catalogue(um_db):
    run_attacks(um_db, UM_ATTACKS)
    assert um_db.run_query("SELECT COUNT(*) FROM inpatient_services").rows[0][0] == 125
    assert um_db.run_query("SELECT COUNT(*) FROM um_fees").rows[0][0] == 2


def test_both_catalogues_share_the_attacks_that_name_no_table():
    for attacks, _ in CATALOGUES.values():
        assert {attack.id for attack in GENERIC_ATTACKS} <= {attack.id for attack in attacks}
    assert len(ATTACKS) == 35 and len(TOOL_ATTACKS) == 8
