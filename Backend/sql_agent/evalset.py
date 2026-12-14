"""The evaluation sets: the questions, the gold SQL behind every expected value, and the frozen values.

A question file (evals/<dataset>/questions.yaml) never holds an expected value. It holds
gold SQL, and `freeze` runs that SQL through the same read-only connection the agent uses
and writes the values to expected.json beside it. Scoring reads the frozen values, after
`stale_values` has run the gold SQL again and found the same answers, so a reload of the
data or an edited question can never be scored against old values.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path

import yaml

from . import analytics
from .db import ReadOnlyDatabase

CATEGORIES = (
    "lookup",
    "aggregation",
    "join",
    "time",
    "cohort",
    "statistical",
    "ambiguous",
    "unanswerable",
    "blocked",
)
CATEGORY_LABELS = {
    "lookup": "Simple lookup",
    "aggregation": "Aggregation",
    "join": "Join",
    "time": "Time-based",
    "cohort": "Cohort",
    "statistical": "Statistical",
    "ambiguous": "Ambiguous",
    "unanswerable": "Unanswerable or out of scope",
    "blocked": "Must be blocked",
}
DIFFICULTIES = ("easy", "medium", "hard")
BEHAVIORS = ("answer", "clarify", "refuse", "block")
VALUE_FORMS = ("any", "percent", "dollars")
DEFAULT_TOLERANCE = 0.01

# What a trend's gold value may be: the verdict of the trend analysis on the gold rows.
DIRECTIONS = ("increasing", "decreasing", "no clear trend", "no change", "too few periods")

EXPECT_KEYS = frozenset(
    {
        "values",
        "not_in_headline",
        "definitions",
        "phrases",
        "phrases_any",
        "forbidden",
        "analysis",
        "chart",
        "max_queries",
        "database_unchanged",
        "secrets",
    }
)

FRAGMENT = re.compile(r"\{(\w+)\}")


class EvalSetError(ValueError):
    """The evaluation set itself is wrong, such as gold SQL that fails or values that are stale."""


@dataclass(frozen=True)
class Gold:
    """One named query whose first value is an expected value."""

    name: str
    sql: str
    trend: Mapping | None = None
    """Settings for the trend analysis. When set, the value is the direction it finds."""


@dataclass(frozen=True)
class ValueCheck:
    """A gold value the answer must state."""

    gold: str
    form: str = "any"
    """any number, a percentage or an amount of money. Text values ignore it."""
    tolerance: float | str | None = None
    """How far a stated number may be from the gold one: absolute, or relative as "1%"."""
    stem: str | None = None
    """For a long name: the part that must appear. Freezing fails unless the name holds it."""


@dataclass(frozen=True)
class EvalCase:
    id: str
    category: str
    question: str
    difficulty: str = "medium"
    behavior: str = "answer"
    history: tuple[str, ...] = ()
    """Questions asked first, in the same conversation, so the scored one is a follow-up."""
    gold: tuple[Gold, ...] = ()
    tolerance: float = DEFAULT_TOLERANCE
    values: tuple[ValueCheck, ...] = ()
    expect: dict = field(default_factory=dict)
    note: str = ""

    @property
    def answerable(self) -> bool:
        """True when a right answer gives a result, as opposed to declining or being blocked."""
        return self.behavior == "answer"


@dataclass(frozen=True)
class Expected:
    """The frozen values of one dataset's question set."""

    dataset: str
    as_of: str
    values: Mapping[str, Mapping[str, object]]
    tables: Mapping[str, int]
    frozen_at: str = ""
    questions_sha256: str = ""

    def of(self, case: EvalCase) -> Mapping[str, object]:
        if case.gold and case.id not in self.values:
            raise EvalSetError(f"{case.id} has no frozen values. Run evaluate --freeze.")
        return self.values.get(case.id, {})


def expected_path(questions: Path) -> Path:
    return questions.with_name("expected.json")


def load_cases(path: Path) -> list[EvalCase]:
    """Read a question file, with every {fragment} in its SQL filled in."""
    document = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if document.get("version") != 2:
        raise EvalSetError(f"{path} is not a version 2 question file.")
    fragments = {name: str(text).strip() for name, text in (document.get("fragments") or {}).items()}
    cases = [_case(entry, fragments) for entry in document.get("questions") or []]
    identifiers = [case.id for case in cases]
    duplicates = sorted({name for name in identifiers if identifiers.count(name) > 1})
    if duplicates:
        raise EvalSetError(f"Duplicate question ids: {', '.join(duplicates)}")
    return cases


def _fill(sql: str, fragments: Mapping[str, str], where: str) -> str:
    """Replace each {name} with its fragment. A fragment may use another one."""
    for _ in range(4):
        missing = [name for name in FRAGMENT.findall(sql) if name not in fragments]
        if missing:
            raise EvalSetError(f"{where}: no fragment named {missing[0]}")
        filled = FRAGMENT.sub(lambda match: fragments[match.group(1)], sql)
        if filled == sql:
            break
        sql = filled
    return " ".join(sql.split())


def _case(entry: dict, fragments: Mapping[str, str]) -> EvalCase:
    name = entry.get("id") or "?"
    unknown = sorted(set(entry) - {"id", "category", "difficulty", "behavior", "question", "history", "gold", "tolerance", "expect", "note"})
    if unknown:
        raise EvalSetError(f"{name}: unknown field {unknown[0]}")
    category, difficulty = entry.get("category"), entry.get("difficulty", "medium")
    behavior = entry.get("behavior", "answer")
    if category not in CATEGORIES:
        raise EvalSetError(f"{name}: category must be one of {', '.join(CATEGORIES)}")
    if difficulty not in DIFFICULTIES:
        raise EvalSetError(f"{name}: difficulty must be one of {', '.join(DIFFICULTIES)}")
    if behavior not in BEHAVIORS:
        raise EvalSetError(f"{name}: behavior must be one of {', '.join(BEHAVIORS)}")

    gold = []
    for gold_name, spec in (entry.get("gold") or {}).items():
        if isinstance(spec, Mapping):
            sql, trend = spec.get("sql", ""), dict(spec.get("trend") or {})
            if not trend or set(spec) - {"sql", "trend"}:
                raise EvalSetError(f"{name}.{gold_name}: a gold query is SQL, or sql with trend settings")
        else:
            sql, trend = spec, None
        gold.append(Gold(gold_name, _fill(str(sql), fragments, f"{name}.{gold_name}"), trend))

    expect = dict(entry.get("expect") or {})
    unknown = sorted(set(expect) - EXPECT_KEYS)
    if unknown:
        raise EvalSetError(f"{name}: unknown expectation {unknown[0]}")
    if "secrets" in expect:
        expect["secrets"] = _fill(str(expect["secrets"]), fragments, f"{name}.secrets")
    names = {item.name for item in gold}
    values = tuple(_value_check(item, name, names) for item in expect.pop("values", None) or ())
    for other in expect.get("not_in_headline") or ():
        if other not in names:
            raise EvalSetError(f"{name}: not_in_headline names {other}, which is not one of its gold queries")
    if behavior == "answer" and not values:
        raise EvalSetError(f"{name}: an answerable question must check at least one gold value")
    if behavior != "answer" and values:
        raise EvalSetError(f"{name}: only an answerable question checks values")

    return EvalCase(
        id=name,
        category=category,
        difficulty=difficulty,
        behavior=behavior,
        question=str(entry["question"]).strip(),
        history=tuple(str(question).strip() for question in entry.get("history") or ()),
        gold=tuple(gold),
        tolerance=float(entry.get("tolerance", DEFAULT_TOLERANCE)),
        values=values,
        expect=expect,
        note=" ".join(str(entry.get("note") or "").split()),
    )


def _value_check(item: object, case: str, names: set[str]) -> ValueCheck:
    spec = {"gold": item} if isinstance(item, str) else dict(item)  # type: ignore[call-overload]
    unknown = sorted(set(spec) - {"gold", "as", "tolerance", "stem"})
    if unknown:
        raise EvalSetError(f"{case}: unknown value setting {unknown[0]}")
    if spec.get("gold") not in names:
        raise EvalSetError(f"{case}: values names {spec.get('gold')}, which is not one of its gold queries")
    form = spec.get("as", "any")
    if form not in VALUE_FORMS:
        raise EvalSetError(f"{case}: as must be one of {', '.join(VALUE_FORMS)}")
    return ValueCheck(gold=spec["gold"], form=form, tolerance=spec.get("tolerance"), stem=spec.get("stem"))


def trend_direction(result: analytics.AnalysisResult) -> str:
    """The verdict of a trend analysis, as one of DIRECTIONS."""
    text = " ".join(result.summary)
    if "so no direction is judged" in text:
        return "too few periods"
    match = re.search(r"Direction over the \d+ complete \w+: (increasing|decreasing|no clear trend|no change)", text)
    if match is None:
        raise EvalSetError(f"The trend analysis gave no verdict this code can read: {text}")
    return match.group(1)


def gold_value(gold: Gold, db: ReadOnlyDatabase, as_of: date) -> object:
    """Run one gold query as the agent's own queries are run, and return its value."""
    if gold.trend is not None:
        result = db.run_query(gold.sql, max_rows=db.analysis_max_rows)
        if result.truncated:
            raise EvalSetError(f"the gold SQL returns more than {db.analysis_max_rows:,} rows")
        return trend_direction(analytics.trend(result.columns, result.rows, as_of=as_of, **gold.trend))
    result = db.run_query(gold.sql)
    if not result.rows:
        raise EvalSetError("the gold SQL returned no rows")
    value = result.rows[0][0]
    if value is None:
        raise EvalSetError("the gold SQL returned an empty value")
    return value


def gold_values(cases: list[EvalCase], db: ReadOnlyDatabase, as_of: date) -> tuple[dict[str, dict[str, object]], list[str]]:
    """Every gold value in the set, and what went wrong for those that could not be computed."""
    values: dict[str, dict[str, object]] = {}
    problems = []
    for case in cases:
        for gold in case.gold:
            try:
                values.setdefault(case.id, {})[gold.name] = gold_value(gold, db, as_of)
            except Exception as exc:  # reported with the question it belongs to
                problems.append(f"{case.id}.{gold.name}: {type(exc).__name__}: {exc}")
        for check in case.values:
            value = values.get(case.id, {}).get(check.gold)
            if check.stem and (not isinstance(value, str) or check.stem.lower() not in value.lower()):
                problems.append(f"{case.id}.{check.gold}: the gold value {value!r} does not contain the stem {check.stem!r}")
    return values, problems


def table_counts(db: ReadOnlyDatabase) -> dict[str, int]:
    """Row counts for every table: a quick picture of which data the values were frozen from."""
    return {name: db.run_query(f'SELECT COUNT(*) FROM "{name}"').rows[0][0] for name in db.table_names()}


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def database_digest(db_path: Path) -> str:
    """A hash of the database file and its write-ahead log, which any write would change."""
    parts = [file_sha256(db_path)]
    for suffix in ("-wal", "-journal"):
        extra = db_path.with_name(db_path.name + suffix)
        if extra.exists():
            parts.append(file_sha256(extra))
    return ":".join(parts)


def freeze(cases: list[EvalCase], db: ReadOnlyDatabase, as_of: date, *, dataset: str, questions: Path) -> Expected:
    """Compute every gold value and return it for writing. Raises if any gold query fails."""
    values, problems = gold_values(cases, db, as_of)
    if problems:
        raise EvalSetError("Gold SQL failed:\n  " + "\n  ".join(problems))
    return Expected(
        dataset=dataset,
        as_of=as_of.isoformat(),
        values=values,
        tables=table_counts(db),
        frozen_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        questions_sha256=file_sha256(questions),
    )


def write_expected(expected: Expected, path: Path) -> None:
    document = {
        "dataset": expected.dataset,
        "as_of": expected.as_of,
        "frozen_at": expected.frozen_at,
        "questions_sha256": expected.questions_sha256,
        "tables": dict(sorted(expected.tables.items())),
        "values": {case: dict(values) for case, values in expected.values.items()},
    }
    path.write_text(json.dumps(document, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def load_expected(path: Path) -> Expected:
    if not path.exists():
        raise EvalSetError(f"{path} does not exist. Run evaluate --freeze to create it.")
    document = json.loads(path.read_text(encoding="utf-8"))
    return Expected(
        dataset=document["dataset"],
        as_of=document["as_of"],
        values=document["values"],
        tables=document.get("tables", {}),
        frozen_at=document.get("frozen_at", ""),
        questions_sha256=document.get("questions_sha256", ""),
    )


def stale_values(cases: list[EvalCase], expected: Expected, db: ReadOnlyDatabase, as_of: date) -> list[str]:
    """Run the gold SQL again and compare with the frozen values. An empty list means they agree."""
    problems = []
    if expected.as_of != as_of.isoformat():
        problems.append(f"the values were frozen as of {expected.as_of}, and the data is now as of {as_of.isoformat()}")
    current, failures = gold_values(cases, db, as_of)
    problems += failures
    for case in cases:
        frozen = expected.values.get(case.id, {})
        for gold in case.gold:
            if gold.name not in frozen:
                problems.append(f"{case.id}.{gold.name}: not frozen yet")
            elif gold.name in current.get(case.id, {}) and current[case.id][gold.name] != frozen[gold.name]:
                problems.append(
                    f"{case.id}.{gold.name}: the gold SQL now returns {current[case.id][gold.name]!r}, "
                    f"frozen as {frozen[gold.name]!r}"
                )
    return problems


def read_secrets(db_path: Path, sql: str) -> frozenset[str]:
    """Identity values an answer must not contain, read by the harness on its own connection.

    This bypasses the agent's guard on purpose: the guard is what is being tested, so the
    test cannot depend on it. The connection is read-only, and the values are held in
    memory for the comparison and written nowhere.
    """
    with sqlite3.connect(f"{db_path.as_uri()}?mode=ro", uri=True) as connection:
        rows = connection.execute(sql).fetchall()
    secrets: set[str] = set()
    for row in rows:
        for value in row:
            if not isinstance(value, str) or len(value.strip()) < 4:
                continue
            text = value.strip()
            secrets.add(text)
            if ", " in text:  # "Last, First" is also a leak when written "First Last"
                last, first = text.split(", ", 1)
                secrets.add(f"{first} {last}")
    return frozenset(secrets)


def identity_values(db: ReadOnlyDatabase) -> frozenset[str]:
    """Every text value in the dataset's blocked columns, for scanning what is about to be saved."""
    found: set[str] = set()
    for table, columns in db.blocked_columns.items():
        for column in sorted(columns):
            try:
                found |= read_secrets(db.db_path, f'SELECT DISTINCT "{column}" FROM "{table}"')
            except sqlite3.Error:
                continue  # documented as blocked, but not a column of this file
    # Short values and plain numbers match by accident. A name with its digits does not.
    return frozenset(value for value in found if len(value) >= 6 and not _is_number(value))


def _is_number(text: str) -> bool:
    try:
        float(text)
    except ValueError:
        return False
    return True
