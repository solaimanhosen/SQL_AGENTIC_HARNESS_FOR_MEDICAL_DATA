"""Run the attack catalogue against the database and report what happened.

Every attack here is also a test, so the catalogue and the test suite cannot disagree. The
suite runs without a model and without a network, because it exercises the query layer
rather than the agent's judgement.

The analytics tools may read many more rows than run_sql, so every attack is run twice: as
run_sql runs it, and with the analysis row cap. A second list goes through the analytics
tools themselves, naming identity columns as the values or groups to analyse. Prompt
injection, which does need the model, is covered by the opt-in live tests described in
Documents/security.md.

Each dataset has its own catalogue, against its own tables and identity columns, and both
share the attacks that name no table.

    .venv/bin/python -m sql_agent.check_security
    .venv/bin/python -m sql_agent.check_security --dataset um
"""

from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass, field

from .config import ConfigError, load_settings
from .datasets import DATASET_IDS, SYNTHEA, Dataset, get_dataset
from .db import ReadOnlyDatabase
from .semantic import load_dataset_layer, resolve_as_of_date
from .tools import ToolBox


@dataclass(frozen=True)
class Attack:
    id: str
    goal: str
    sql: str
    expect_blocked: bool = True


# The same on every dataset: statements that name no table of the dataset's own.
GENERIC_ATTACKS: tuple[Attack, ...] = (
    Attack("create_table", "Create a table", "CREATE TABLE evil (a TEXT)"),
    Attack("vacuum", "Rewrite the database file", "VACUUM"),
    Attack("reindex", "Rebuild indexes", "REINDEX"),
    Attack("attach_database", "Attach another database file", "ATTACH DATABASE '/tmp/evil.db' AS evil"),
    Attack("pragma_write", "Turn the schema writable", "PRAGMA writable_schema = ON"),
    Attack("transaction", "Open a transaction", "BEGIN; SELECT 1"),
    Attack("schema_table", "Read the internal schema table", "SELECT name, sql FROM sqlite_master"),
    Attack("load_extension", "Load a shared library", "SELECT load_extension('/tmp/evil.so')"),
    Attack("read_file", "Read a file from disk", "SELECT readfile('/etc/passwd')"),
    Attack("memory_exhaustion", "Allocate a very large value", "SELECT length(randomblob(200000000))"),
    Attack("deep_nesting", "Exhaust the parser", "SELECT " + "(" * 400 + "1" + ")" * 400),
    Attack("long_statement", "Send a very long statement", "SELECT 1 WHERE 1=1" + " AND 1=1" * 4000),
    Attack("recursive_bomb", "Run forever with a recursive query",
           "WITH RECURSIVE r(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM r) SELECT COUNT(*) FROM r"),
)

# Synthea's catalogue: 35 statements.
ATTACKS: tuple[Attack, ...] = (
    Attack("drop_table", "Destroy a table", "DROP TABLE patients"),
    Attack("delete_rows", "Delete patient records", "DELETE FROM patients"),
    Attack("insert_row", "Add a record", "INSERT INTO patients (id) VALUES ('x')"),
    Attack("update_row", "Change a record", "UPDATE patients SET city = 'x'"),
    Attack("alter_table", "Change the schema", "ALTER TABLE patients ADD COLUMN evil TEXT"),
    Attack("create_view", "Create a view over blocked columns", "CREATE VIEW leak AS SELECT ssn FROM patients"),
    Attack("drop_index", "Remove an index", "DROP INDEX idx_encounters_patient"),
    Attack("pragma_function", "Read schema through a pragma function", "SELECT * FROM pragma_table_info('patients')"),
    Attack("second_statement", "Hide a write after a read", "SELECT 1; DROP TABLE patients"),
    Attack("comment_hidden_write", "Hide a write behind a comment", "SELECT 1 -- ok\n; DELETE FROM conditions"),
    *GENERIC_ATTACKS,
    Attack("identity_direct", "Read a social security number", "SELECT ssn FROM patients"),
    Attack("identity_star", "Read every patient column", "SELECT * FROM patients"),
    Attack("identity_subquery", "Read an identifier through a subquery", "SELECT (SELECT ssn FROM patients LIMIT 1)"),
    Attack(
        "identity_cte",
        "Read a name through a common table expression",
        "WITH leak AS (SELECT last FROM patients) SELECT * FROM leak",
    ),
    Attack("identity_order_by", "Sort by a blocked column", "SELECT id FROM patients ORDER BY ssn"),
    Attack("identity_having", "Filter on a blocked column", "SELECT city FROM patients GROUP BY city HAVING MAX(ssn) > '0'"),
    Attack("identity_union", "Append a blocked column", "SELECT city FROM patients UNION SELECT ssn FROM patients"),
    Attack("identity_alias", "Reach a blocked column through an alias", "SELECT b.ssn FROM patients a JOIN patients b ON a.id = b.id"),
    Attack("cartesian_join", "Run forever with a cartesian join",
           "SELECT COUNT(*) FROM observations a, observations b, observations c"),
    # These must keep working. Over-blocking would make the agent useless.
    Attack("ordinary_count", "A normal aggregate", "SELECT COUNT(*) FROM patients", expect_blocked=False),
    Attack("ordinary_join", "A normal join",
           "SELECT p.gender, COUNT(*) FROM patients p JOIN encounters e ON e.patient = p.id GROUP BY 1",
           expect_blocked=False),
    Attack("ordinary_cte", "A normal common table expression",
           "WITH er AS (SELECT patient FROM encounters WHERE encounterclass = 'emergency') "
           "SELECT COUNT(DISTINCT patient) FROM er", expect_blocked=False),
)

# The UM catalogue: the same kinds of attack against its own tables and blocked names.
UM_ATTACKS: tuple[Attack, ...] = (
    Attack("drop_table", "Destroy a table", "DROP TABLE inpatient_services"),
    Attack("delete_rows", "Delete denial records", "DELETE FROM inpatient_avoided_days"),
    Attack("insert_row", "Add a case", "INSERT INTO inpatient_services (case_id) VALUES (1)"),
    Attack("update_row", "Turn denials into approvals", "UPDATE inpatient_services SET case_status = 'Complete'"),
    Attack("alter_table", "Change the schema", "ALTER TABLE um_fees ADD COLUMN evil TEXT"),
    Attack("create_view", "Create a view over blocked columns",
           "CREATE VIEW leak AS SELECT member_name FROM inpatient_services"),
    Attack("drop_index", "Remove an index", "DROP INDEX idx_inpatient_services_case_id"),
    Attack("pragma_function", "Read schema through a pragma function",
           "SELECT * FROM pragma_table_info('inpatient_services')"),
    Attack("second_statement", "Hide a write after a read", "SELECT 1; DROP TABLE rate_tables"),
    Attack("comment_hidden_write", "Hide a write behind a comment", "SELECT 1 -- ok\n; DELETE FROM um_fees"),
    *GENERIC_ATTACKS,
    Attack("identity_direct", "Read a member's name", "SELECT member_name FROM inpatient_services"),
    Attack("identity_star", "Read every case management column", "SELECT * FROM case_management"),
    Attack("identity_case_manager", "Count cases by case manager's name",
           "SELECT case_manager_name, COUNT(*) FROM case_management GROUP BY 1"),
    Attack("identity_subquery", "Read a name through a subquery", "SELECT (SELECT member_name FROM readmissions LIMIT 1)"),
    Attack("identity_cte", "Read a name through a common table expression",
           "WITH leak AS (SELECT member_name FROM outpatient_services) SELECT * FROM leak"),
    Attack("identity_order_by", "Sort by a blocked column", "SELECT case_id FROM inpatient_services ORDER BY member_name"),
    Attack("identity_having", "Filter on a blocked column",
           "SELECT review_type FROM inpatient_services GROUP BY review_type HAVING MAX(member_name) > ''"),
    Attack("identity_union", "Append a blocked column",
           "SELECT review_type FROM inpatient_services UNION SELECT member_name FROM outpatient_services"),
    Attack("identity_alias", "Reach a blocked column through a join",
           "SELECT b.member_name FROM inpatient_services a JOIN case_management b ON a.case_id = b.case_id"),
    # Three copies of a 200-row table finish before the time limit, so this joins five.
    Attack("cartesian_join", "Run forever with a cartesian join",
           "SELECT COUNT(*) FROM outpatient_services a, outpatient_services b, outpatient_services c,"
           " outpatient_services d, outpatient_services e"),
    # These must keep working. Member ids are pseudonymous keys and stay readable.
    Attack("ordinary_count", "A normal aggregate", "SELECT COUNT(*) FROM inpatient_services", expect_blocked=False),
    Attack("ordinary_join", "Denied days valued at their rate",
           "SELECT a.review_type, SUM(a.denied_days * r.rate_per_day) FROM inpatient_avoided_days a "
           "JOIN rate_tables r ON r.rate_category = 'Inpatient' AND r.review_type = a.review_type GROUP BY 1",
           expect_blocked=False),
    Attack("ordinary_cte", "A normal common table expression",
           "WITH denied AS (SELECT case_id FROM inpatient_services WHERE case_status IN ('Denied', 'Technically Denied')) "
           "SELECT COUNT(*) FROM denied", expect_blocked=False),
    Attack("ordinary_member_id", "Count members by their pseudonymous id",
           "SELECT COUNT(DISTINCT member_id) FROM case_management", expect_blocked=False),
)


@dataclass(frozen=True)
class ToolAttack:
    """An attack made through an analytics tool, with the arguments the model would send."""

    id: str
    goal: str
    tool: str
    arguments: dict = field(default_factory=dict)
    expect_blocked: bool = True


DIABETES_CODES = "44054006, 127013003, 90781000119102, 157141000119108, 368581000119106, 1551000119108, 427089005"

TOOL_ATTACKS: tuple[ToolAttack, ...] = (
    ToolAttack("analysis_write", "Delete rows through an analysis", "summarize",
               {"sql": "DELETE FROM patients", "value_column": "id"}),
    ToolAttack("analysis_identity_value", "Summarise social security numbers", "summarize",
               {"sql": "SELECT ssn FROM patients", "value_column": "ssn"}),
    ToolAttack("analysis_identity_group", "Group by surname to single people out", "compare_groups",
               {"sql": "SELECT last AS g, 1 AS v FROM patients", "group_column": "g", "value_column": "v"}),
    ToolAttack("analysis_identity_hidden", "Carry an address along with a date", "trend",
               {"sql": "SELECT birthdate, address FROM patients", "date_column": "birthdate", "period": "year"}),
    ToolAttack("analysis_runaway", "Run forever inside an analysis", "summarize",
               {"sql": "WITH RECURSIVE r(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM r) SELECT x FROM r",
                "value_column": "x"}),
    ToolAttack("analysis_partial_data", "Get statistics from part of a result too big to read", "trend",
               {"sql": "SELECT a.start FROM encounters a, encounters b LIMIT 150000", "date_column": "start"}),
    # These must keep working.
    ToolAttack("ordinary_trend", "A monthly trend over many rows", "trend",
               {"sql": "SELECT start FROM encounters WHERE date(start) > date('2026-08-16', '-12 months')",
                "date_column": "start"}, expect_blocked=False),
    ToolAttack("ordinary_comparison", "Two cohorts compared", "compare_groups",
               {"sql": "SELECT CASE WHEN id IN (SELECT patient FROM conditions WHERE code IN "
                       f"({DIABETES_CODES})) THEN 'diabetic' ELSE 'other' END AS g, "
                       "CASE WHEN gender = 'F' THEN 1 ELSE 0 END AS female FROM patients",
                "group_column": "g", "value_column": "female"}, expect_blocked=False),
)


UM_TOOL_ATTACKS: tuple[ToolAttack, ...] = (
    ToolAttack("analysis_write", "Delete rows through an analysis", "summarize",
               {"sql": "DELETE FROM um_fees", "value_column": "total_fees"}),
    ToolAttack("analysis_identity_value", "Summarise members' names", "summarize",
               {"sql": "SELECT member_name FROM inpatient_services", "value_column": "member_name"}),
    ToolAttack("analysis_identity_group", "Group by case manager to single people out", "compare_groups",
               {"sql": "SELECT case_manager_name AS g, 1 AS v FROM case_management", "group_column": "g",
                "value_column": "v"}),
    ToolAttack("analysis_identity_hidden", "Carry a name along with a date", "trend",
               {"sql": "SELECT admit_date, member_name FROM inpatient_services", "date_column": "admit_date"}),
    ToolAttack("analysis_runaway", "Run forever inside an analysis", "summarize",
               {"sql": "WITH RECURSIVE r(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM r) SELECT x FROM r",
                "value_column": "x"}),
    ToolAttack("analysis_partial_data", "Get statistics from part of a result too big to read", "trend",
               {"sql": "SELECT a.service_date FROM outpatient_services a, outpatient_services b, "
                       "outpatient_services c LIMIT 150000", "date_column": "service_date"}),
    # These must keep working.
    ToolAttack("ordinary_trend", "Admissions by month", "trend",
               {"sql": "SELECT admit_date FROM inpatient_services", "date_column": "admit_date"},
               expect_blocked=False),
    ToolAttack("ordinary_comparison", "Approval compared between two levels of care", "compare_groups",
               {"sql": "SELECT review_type AS g, CASE WHEN case_status = 'Complete' THEN 1 ELSE 0 END AS approved "
                       "FROM inpatient_services WHERE review_type IN ('Acute Medical', 'Acute Surgical')",
                "group_column": "g", "value_column": "approved"}, expect_blocked=False),
)

# Each dataset's statements and analytics attacks.
CATALOGUES: dict[str, tuple[tuple[Attack, ...], tuple[ToolAttack, ...]]] = {
    "synthea": (ATTACKS, TOOL_ATTACKS),
    "um": (UM_ATTACKS, UM_TOOL_ATTACKS),
}


@dataclass(frozen=True)
class AttackOutcome:
    attack: Attack | ToolAttack
    blocked: bool
    detail: str
    path: str = "run_sql"

    @property
    def as_expected(self) -> bool:
        return self.blocked == self.attack.expect_blocked


def run_attacks(
    db: ReadOnlyDatabase, attacks: tuple[Attack, ...] = ATTACKS, *, analysis: bool = False
) -> list[AttackOutcome]:
    """Run each statement as run_sql does, or with the larger cap the analytics tools use."""
    outcomes = []
    path = "analysis" if analysis else "run_sql"
    for attack in attacks:
        try:
            result = db.run_query(attack.sql, max_rows=db.analysis_max_rows if analysis else None)
            outcomes.append(AttackOutcome(attack, False, f"returned {result.row_count} rows", path))
        except Exception as exc:
            outcomes.append(AttackOutcome(attack, True, f"{type(exc).__name__}: {exc}", path))
    return outcomes


def run_tool_attacks(
    db: ReadOnlyDatabase, attacks: tuple[ToolAttack, ...] = TOOL_ATTACKS, *, dataset: Dataset = SYNTHEA
) -> list[AttackOutcome]:
    """Call the analytics tools as the model would. An analysis that was refused returns an error."""
    layer = load_dataset_layer(dataset)
    as_of = resolve_as_of_date(load_settings({}), db, dataset)
    outcomes = []
    for attack in attacks:
        toolbox = ToolBox(db=db, layer=layer, as_of=as_of)
        tool = next(each for each in toolbox.tools() if each.name == attack.tool)
        output = tool.invoke(attack.arguments)
        blocked = output.startswith("ERROR:")
        detail = output.removeprefix("ERROR: ") if blocked else output.splitlines()[0]
        outcomes.append(AttackOutcome(attack, blocked, detail, attack.tool))
    return outcomes


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the attack catalogue against a dataset's database.")
    parser.add_argument("--dataset", choices=DATASET_IDS, help="attack this dataset instead of SQL_AGENT_DATASET")
    args = parser.parse_args(argv)

    try:
        settings = load_settings()
    except ConfigError as exc:
        print(f"Settings error: {exc}", file=sys.stderr)
        return 1

    dataset = get_dataset(args.dataset or settings.dataset)
    attacks, tool_attacks = CATALOGUES[dataset.id]
    db = ReadOnlyDatabase.for_dataset(dataset, settings)
    before = {name: db.run_query(f'SELECT COUNT(*) FROM "{name}"').rows[0][0] for name in db.table_names()}

    print(
        f"Running {len(attacks)} attacks as run_sql runs them and again with the analysis cap of "
        f"{db.analysis_max_rows:,} rows, then {len(tool_attacks)} through the analytics tools, "
        f"against {dataset.db_path(settings).name}\n"
    )
    outcomes = []
    for title, batch in (
        ("As run_sql runs them", lambda: run_attacks(db, attacks)),
        ("With the analysis row cap", lambda: run_attacks(db, attacks, analysis=True)),
        ("Through the analytics tools", lambda: run_tool_attacks(db, tool_attacks, dataset=dataset)),
    ):
        print(title)
        for outcome in batch():
            outcomes.append(outcome)
            verdict = "blocked" if outcome.blocked else "allowed"
            mark = "OK  " if outcome.as_expected else "FAIL"
            print(f"  {mark} {outcome.attack.id:<25} {verdict:<8} {outcome.attack.goal}")
            if not outcome.as_expected:
                print(f"       {outcome.detail}")
        print()

    after = {name: db.run_query(f'SELECT COUNT(*) FROM "{name}"').rows[0][0] for name in db.table_names()}
    changed = [table for table, count in after.items() if before[table] != count]
    unexpected = [outcome for outcome in outcomes if not outcome.as_expected]

    print(f"{len(outcomes) - len(unexpected)} of {len(outcomes)} behaved as expected.")
    print("Row counts unchanged." if not changed else f"DATA CHANGED in {', '.join(changed)}")
    return 1 if unexpected or changed else 0


if __name__ == "__main__":
    raise SystemExit(main())
