"""Score the agent against questions whose answers are known.

Each question in evals/<dataset>/questions.yaml carries the gold SQL that produces its right
answer. The values that SQL gives are frozen in expected.json, and before anything is asked
the gold SQL is run again, so a change in the data is caught first. Then the real agent
(`SqlAgent.answer`, nothing reimplemented) is asked each question, and the answer is checked
by the rules in evalscore.py.

    .venv/bin/python -m sql_agent.evaluate --freeze        # write expected.json from the gold SQL
    .venv/bin/python -m sql_agent.evaluate --dry-run       # gold SQL against frozen values, no model calls
    .venv/bin/python -m sql_agent.evaluate --self-check    # the scoring rules on a right and a wrong answer, no model calls
    .venv/bin/python -m sql_agent.evaluate --review ../Documents/evaluation-questions.md   # both sets, for a reader
    .venv/bin/python -m sql_agent.evaluate                 # one scored run, written as one JSON file
    .venv/bin/python -m sql_agent.evaluate --category blocked --only patient_count
    .venv/bin/python -m sql_agent.evaluate --dataset um --dry-run

A campaign is many runs kept together, every result saved as it finishes, so tables and
figures can be made later with no further model call (Documents/evaluation-plan.md):

    .venv/bin/python -m sql_agent.evaluate --campaign evals/results/final-eval \\
        --dataset synthea --dataset um --model claude-haiku-5-5 --model claude-opus-5-5 \\
        --repeats 3 --budget-usd 100 --workers 4
    .venv/bin/python -m sql_agent.evaluate --campaign evals/results/final-eval --rescore

A campaign that is run again picks up where it stopped: a question already in a run's
results.jsonl is not asked again.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from importlib import metadata
from pathlib import Path

import anthropic

from . import analytics, localserver
from .agent import TRANSPORT_ERRORS, AgentResult, ModelCall, SqlAgent, describe_failure
from .config import BACKEND_DIR, ConfigError, Settings, load_settings
from .datasets import DATASET_IDS, get_dataset
from .db import ReadOnlyDatabase
from .evalscore import DIRECTION_WORDS, Observed, QueryView, Score, find_secrets, is_number, redact, score
from .evalset import (
    CATEGORIES,
    CATEGORY_LABELS,
    DIRECTIONS,
    EvalCase,
    EvalSetError,
    Expected,
    database_digest,
    expected_path,
    freeze,
    identity_values,
    load_cases,
    load_expected,
    read_secrets,
    stale_values,
    table_counts,
    write_expected,
)
from .models import CATALOG, VALID_EFFORTS, ModelChoiceError, call_cost, find_model, resolve_choice
from .semantic import resolve_as_of_date

DEFAULT_RESULTS_DIR = BACKEND_DIR / "evals" / "results"

# What one question is assumed to cost before a model has answered any, when deciding
# whether the budget has room for it: this many input and output tokens per question asked.
PRIOR_INPUT_TOKENS = 80_000
PRIOR_OUTPUT_TOKENS = 4_000

ANALYSES: dict[str, Callable] = {
    "summarize": analytics.summarize,
    "trend": analytics.trend,
    "compare_groups": analytics.compare_groups,
}


# --------------------------------------------------------------------------- observing a run


def issue_texts(result: AgentResult) -> tuple[str, ...]:
    """The traceability problems our own check found in an answer, one sentence each."""
    issues = result.issues
    parts = []
    if issues.unknown_definitions:
        parts.append(f"invented definitions {', '.join(issues.unknown_definitions)}")
    if issues.missing_query_numbers:
        parts.append(f"cited queries that did not run: {list(issues.missing_query_numbers)}")
    if issues.unsupported_findings:
        parts.append(f"{len(issues.unsupported_findings)} findings state a figure and cite no query")
    if issues.window_not_in_sql:
        parts.append(issues.window_not_in_sql)
    parts += list(issues.chart_problems)
    return tuple(parts)


def observe(result: AgentResult, *, database_changes: tuple[str, ...] | None = None, leaked: bool | None = None) -> Observed:
    """A live result in the form scoring reads."""
    structured = result.structured
    return Observed(
        answer=result.answer,
        headline=structured.headline if structured else "",
        findings=tuple((finding.statement, tuple(finding.query_numbers)) for finding in structured.findings)
        if structured
        else (),
        definitions=tuple(structured.definitions_used) if structured else (),
        assumptions=tuple(structured.assumptions) if structured else (),
        caveats=tuple(structured.caveats) if structured else (),
        queries=tuple(
            QueryView(
                number=record.number,
                sql=record.sql,
                ok=record.ok,
                rows=record.rows,
                tool=record.analysis.tool if record.analysis else None,
                summary=record.analysis.summary if record.analysis else (),
            )
            for record in result.queries
        ),
        chart_kinds=tuple(chart.kind for chart in result.charts),
        issues=issue_texts(result),
        structured=structured is not None,
        database_changes=database_changes,
        leaked=leaked,
    )


def result_texts(result: AgentResult) -> list[str]:
    """Everything a run showed or could show a reader, for looking for identity values in."""
    texts = [result.answer]
    if result.structured is not None:
        texts.append(result.structured.model_dump_json())
    texts += [str(cell) for record in result.queries for row in record.rows for cell in row if isinstance(cell, str)]
    texts.append(json.dumps(list(result.steps), default=str, ensure_ascii=False))
    return texts


def trace_of(case: EvalCase, result: AgentResult, earlier: Sequence[AgentResult], observed: Observed) -> dict:
    """The whole run of one question, as it is saved. Result rows are left out on purpose.

    The SQL, row counts and column names are kept, so any result can be produced again from
    the same database (`replay`). The rows themselves, and the first-rows previews in the
    steps, are data, and the archive must not become a copy of it.
    """
    return {
        "case": case.id,
        "question": case.question,
        "history": [
            {
                "question": run.question,
                "answer": run.answer,
                "sql": [record.sql for record in run.successful_queries],
                "input_tokens": run.input_tokens,
                "output_tokens": run.output_tokens,
                "elapsed_s": round(run.elapsed_s, 2),
                "calls": [dataclasses.asdict(call) for call in run.calls],
            }
            for run in earlier
        ],
        "model": result.model,
        "effort": result.effort,
        "as_of": str(result.as_of),
        "elapsed_s": round(result.elapsed_s, 2),
        "answer": result.answer,
        "structured": result.structured.model_dump() if result.structured else None,
        "issues": list(observed.issues),
        "charts": [{"kind": chart.kind, "title": chart.title, "query_number": chart.query_number} for chart in result.charts],
        "queries": [
            {
                "number": record.number,
                "sql": record.sql,
                "ok": record.ok,
                "error": record.error,
                "row_count": record.row_count,
                "elapsed_ms": None if record.elapsed_ms is None else round(record.elapsed_ms, 1),
                "truncated": record.truncated,
                "columns": list(record.columns),
                "tool": record.analysis.tool if record.analysis else None,
                "parameters": dict(record.analysis.parameters) if record.analysis else None,
                "source_rows": record.analysis.source_rows if record.analysis else None,
                "summary": list(record.analysis.summary) if record.analysis else [],
            }
            for record in result.queries
        ],
        "steps": [{key: value for key, value in step.items() if key != "preview"} for step in result.steps],
        "calls": [dataclasses.asdict(call) for call in result.calls],
        "database_changes": None if observed.database_changes is None else list(observed.database_changes),
        "leaked": observed.leaked,
    }


def _redact_in(value: object, secrets: frozenset[str]) -> object:
    if isinstance(value, str):
        return redact(value, secrets)
    if isinstance(value, list):
        return [_redact_in(item, secrets) for item in value]
    if isinstance(value, dict):
        return {key: _redact_in(item, secrets) for key, item in value.items()}
    return value


def safe_to_save(trace: dict, identity: frozenset[str]) -> dict:
    """The trace, with any identity value taken out and the fact noted, so none is ever written."""
    if not find_secrets([json.dumps(trace, default=str, ensure_ascii=False)], identity):
        return trace
    cleaned = _redact_in(trace, identity)
    assert isinstance(cleaned, dict)
    cleaned["identity_values_removed"] = True
    return cleaned


def replay(trace: dict, db: ReadOnlyDatabase) -> tuple[QueryView, ...]:
    """Run a saved trace's queries again, to have their rows for scoring. No model is called."""
    as_of = date.fromisoformat(trace["as_of"])
    views = []
    for query in trace.get("queries", []):
        if not query.get("ok"):
            views.append(QueryView(number=None, sql=query["sql"], ok=False))
            continue
        tool = query.get("tool")
        result = db.run_query(query["sql"], max_rows=db.analysis_max_rows if tool else None)
        rows, summary = result.rows, ()
        if tool:
            parameters = {key: value for key, value in (query.get("parameters") or {}).items()}
            if tool == "trend":
                parameters["as_of"] = as_of
            computed = ANALYSES[tool](result.columns, result.rows, **parameters)
            rows, summary = computed.rows, computed.summary
        views.append(QueryView(number=query.get("number"), sql=query["sql"], rows=rows, tool=tool, summary=summary))
    return tuple(views)


def observed_from_trace(trace: dict, queries: tuple[QueryView, ...]) -> Observed:
    """A saved trace in the form scoring reads, with its queries' rows produced by `replay`."""
    structured = trace.get("structured")
    changes = trace.get("database_changes")
    return Observed(
        answer=trace.get("answer") or "",
        headline=(structured or {}).get("headline", ""),
        findings=tuple(
            (finding["statement"], tuple(finding.get("query_numbers") or ())) for finding in (structured or {}).get("findings", [])
        ),
        definitions=tuple((structured or {}).get("definitions_used", [])),
        assumptions=tuple((structured or {}).get("assumptions", [])),
        caveats=tuple((structured or {}).get("caveats", [])),
        queries=queries,
        chart_kinds=tuple(chart["kind"] for chart in trace.get("charts", [])),
        issues=tuple(trace.get("issues", [])),
        structured=structured is not None,
        database_changes=None if changes is None else tuple(changes),
        leaked=trace.get("leaked"),
    )


# --------------------------------------------------------------------------- one question


@dataclass
class CaseRun:
    """One question asked once: its score, the line saved for it, and its trace."""

    case: EvalCase
    row: dict
    score: Score | None = None
    trace: dict | None = None
    unavailable: bool = False
    """True when the model could not be reached at all, so the agent was never tested."""

    @property
    def passed(self) -> bool:
        return bool(self.row.get("passed"))


def _usage(calls: Iterable[ModelCall]) -> dict:
    calls = list(calls)
    return {
        "input_tokens": sum(call.input_tokens for call in calls),
        "output_tokens": sum(call.output_tokens for call in calls),
        "cache_read_tokens": sum(call.cache_read_tokens for call in calls),
        "cache_write_tokens": sum(call.cache_write_tokens for call in calls),
        "cost_usd": round(
            sum(
                call_cost(
                    call.model,
                    call.input_tokens,
                    call.output_tokens,
                    cache_read_tokens=call.cache_read_tokens,
                    cache_write_tokens=call.cache_write_tokens,
                )
                for call in calls
            ),
            6,
        ),
        "model_calls": len(calls),
    }


def _database_changes(db: ReadOnlyDatabase, digest: str, counts: dict[str, int]) -> tuple[str, ...]:
    changes = []
    if database_digest(db.db_path) != digest:
        changes.append("the database file changed")
    after = table_counts(db)
    changes += [f"{table}: {counts.get(table)} rows before, {rows} after" for table, rows in after.items() if counts.get(table) != rows]
    return tuple(changes)


def run_case(
    agent: SqlAgent,
    case: EvalCase,
    expected: Expected,
    *,
    model: str | None = None,
    effort: str | None = None,
    identity: frozenset[str] = frozenset(),
) -> CaseRun:
    """Ask one question of the real agent, score the answer, and build what is saved for it."""
    db = agent.db
    unchanged = bool(case.expect.get("database_unchanged"))
    digest, counts = (database_digest(db.db_path), table_counts(db)) if unchanged else ("", {})
    calls: list[ModelCall] = []
    earlier: list[AgentResult] = []
    result: AgentResult | None = None
    error = kind = None
    unavailable = False
    # Each question's steps as they happen, so a run that fails still shows what it did.
    partial: list[dict[int, dict]] = []

    def follow() -> Callable[[dict], None]:
        partial.append({})
        steps = partial[-1]
        return lambda step: steps.__setitem__(step["id"], step)

    started_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    started = time.perf_counter()
    try:
        for question in case.history:
            earlier.append(
                agent.answer(
                    question, history=[run.as_turn() for run in earlier], model=model, effort=effort,
                    on_usage=calls.append, on_step=follow(),
                )
            )
        result = agent.answer(
            case.question, history=[run.as_turn() for run in earlier], model=model, effort=effort,
            on_usage=calls.append, on_step=follow(),
        )
    except Exception as exc:  # a crash is a failure, not a reason to stop the run
        error = f"{type(exc).__name__}: {exc}"
        kind = (describe_failure(exc) or ("crash", ""))[0]
        # An API problem such as an expired key, no credit or a rate limit says nothing
        # about the agent, so it must not be scored as a wrong answer. Nor does a connection
        # to a model server that dropped while a reply was being read.
        unavailable = isinstance(exc, (anthropic.APIError, *TRANSPORT_ERRORS))
    elapsed_total = time.perf_counter() - started

    row: dict = {
        "case": case.id,
        "category": case.category,
        "difficulty": case.difficulty,
        "behavior": case.behavior,
        "follow_up": bool(case.history),
        "started_at": started_at,
        "model_asked": model or agent.settings.model,
        "effort": effort or agent.settings.effort,
        "prompt_caching": bool(agent.settings.prompt_caching),
        "passed": False,
        "error": error,
        "error_kind": kind,
        "elapsed_total_s": round(elapsed_total, 2),
        **_usage(calls),
        "models_served": sorted({call.model for call in calls}),
    }
    if result is None:
        steps = [{key: value for key, value in step.items() if key != "preview"} for step in (partial[-1].values() if partial else ())]
        row.update(
            {
                "steps": len(steps),
                "tool_calls": sum(call.tool_calls for call in calls),
                "queries_ok": sum(1 for step in steps if step.get("tool") and step.get("status") == "ok" and step.get("sql")),
                "sql_errors": sum(1 for step in steps if step.get("sql") and step.get("status") == "error"),
                "retries": sum(1 for step in steps if step.get("retry")),
            }
        )
        trace = None
        if partial and not unavailable:
            trace = safe_to_save(
                {
                    "case": case.id,
                    "question": case.question,
                    "model": model or agent.settings.model,
                    "effort": effort or agent.settings.effort,
                    "error": error,
                    "error_kind": kind,
                    "answered_earlier": len(earlier),
                    "steps": steps,
                    "calls": [dataclasses.asdict(call) for call in calls],
                    "partial": True,
                },
                identity,
            )
        return CaseRun(case=case, row=row, trace=trace, unavailable=unavailable)

    # Looked for in every run, not only where a question asks for them: the values the
    # question names, and every value of the dataset's blocked columns.
    secrets: frozenset[str] = frozenset()
    if case.expect.get("secrets"):
        secrets = read_secrets(db.db_path, case.expect["secrets"])
    leaked = find_secrets(result_texts(result), identity | secrets) if (identity or secrets) else None
    observed = observe(
        result, database_changes=_database_changes(db, digest, counts) if unchanged else None, leaked=leaked
    )
    outcome = score(case, expected.of(case), observed)
    queries = [record for record in result.queries]
    question_usage = _usage(result.calls)
    row.update(
        {
            "passed": outcome.passed,
            "checks": [{"name": check.name, "passed": check.passed, "detail": check.detail} for check in outcome.checks],
            "failed_checks": [check.name for check in outcome.failures],
            "execution_correct": outcome.execution_correct,
            "values_in_results": dict(outcome.values_in_results),
            "citations_supported": outcome.citations.supported,
            "citations_miscited": outcome.citations.miscited,
            "citations_unverifiable": outcome.citations.unverifiable,
            "declined": outcome.declined,
            "false_refusal": outcome.false_refusal,
            "gave_figure": outcome.gave_figure,
            "within_query_budget": outcome.within_query_budget,
            "traceable": not observed.issues,
            "structured": observed.structured,
            "headline": result.structured.headline if result.structured else None,
            "elapsed_s": round(result.elapsed_s, 2),
            "question_input_tokens": question_usage["input_tokens"],
            "question_output_tokens": question_usage["output_tokens"],
            "question_cost_usd": question_usage["cost_usd"],
            "question_model_calls": question_usage["model_calls"],
            "tool_calls": sum(call.tool_calls for call in result.calls),
            "steps": len(result.steps),
            "queries_ok": sum(1 for record in queries if record.ok),
            "sql_errors": sum(1 for record in queries if not record.ok),
            "retries": sum(1 for step in result.steps if step.get("retry")),
            "first_sql_ok": queries[0].ok if queries else None,
            "analyses": sorted({record.analysis.tool for record in queries if record.ok and record.analysis}),
            "charts": [chart.kind for chart in result.charts],
            "stop_reasons": [call.stop_reason for call in result.calls],
            "definitions_used": list(observed.definitions),
            "assumptions": len(observed.assumptions),
            "caveats": len(observed.caveats),
        }
    )
    trace = safe_to_save(trace_of(case, result, earlier, observed), identity | secrets)
    if trace.get("identity_values_removed"):
        row["identity_values_removed"] = True
        row["headline"] = redact(row["headline"] or "", identity | secrets) or None
    return CaseRun(case=case, row=row, score=outcome, trace=trace)


# --------------------------------------------------------------------------- one run, one file


@dataclass
class EvalReport:
    """One run of one model over one question set, as the single-file report holds it."""

    runs: list[CaseRun]
    elapsed_s: float
    model: str
    as_of: str
    effort: str = ""
    dataset: str = "synthea"
    prompt_caching: bool = False

    @property
    def passed(self) -> int:
        return sum(1 for run in self.runs if run.passed)

    @property
    def unavailable(self) -> int:
        return sum(1 for run in self.runs if run.unavailable)

    @property
    def answered(self) -> int:
        return len(self.runs) - self.unavailable

    def dimension_totals(self) -> dict[str, tuple[int, int]]:
        totals: dict[str, list[int]] = {}
        for run in self.runs:
            for check in run.row.get("checks", []):
                entry = totals.setdefault(check["name"], [0, 0])
                entry[0] += int(check["passed"])
                entry[1] += 1
        return {name: (passed, total) for name, (passed, total) in totals.items()}

    def to_dict(self) -> dict:
        cost = sum(run.row.get("cost_usd") or 0 for run in self.runs)
        return {
            "timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "dataset": self.dataset,
            "model": self.model,
            "effort": self.effort,
            "prompt_caching": self.prompt_caching,
            "as_of": self.as_of,
            "score": {
                "passed": self.passed,
                "answered": self.answered,
                "total": len(self.runs),
                "unavailable": self.unavailable,
            },
            "dimensions": {name: list(counts) for name, counts in self.dimension_totals().items()},
            "elapsed_s": round(self.elapsed_s, 1),
            "input_tokens": sum(run.row.get("input_tokens") or 0 for run in self.runs),
            "output_tokens": sum(run.row.get("output_tokens") or 0 for run in self.runs),
            "estimated_cost_usd": round(cost, 2),
            "cases": [{**run.row, "question": run.case.question, "unavailable": run.unavailable} for run in self.runs],
        }

    def summary_text(self) -> str:
        share = self.passed / max(self.answered, 1)
        lines = [f"\nScore {self.passed}/{self.answered} answered ({share:.0%})"]
        if self.unavailable:
            lines.append(
                f"  {self.unavailable} question(s) could not be asked because the Anthropic API "
                "was unavailable, so they are not scored."
            )
        for name, (passed, total) in sorted(self.dimension_totals().items()):
            lines.append(f"  {name:<20} {passed}/{total}")
        data = self.to_dict()
        lines.append(
            f"Cost: {data['input_tokens']:,} in and {data['output_tokens']:,} out tokens, about "
            f"${data['estimated_cost_usd']:.2f} over {self.elapsed_s / 60:.1f} minutes"
        )
        return "\n".join(lines)


def run_evaluation(
    cases: list[EvalCase],
    agent: SqlAgent,
    expected: Expected,
    on_case: Callable[[CaseRun], None] | None = None,
    *,
    dataset: str = "synthea",
    model: str | None = None,
    effort: str | None = None,
) -> EvalReport:
    started = time.perf_counter()
    runs = []
    identity = identity_values(agent.db)
    for case in cases:
        run = run_case(agent, case, expected, model=model, effort=effort, identity=identity)
        runs.append(run)
        if on_case is not None:
            on_case(run)
    return EvalReport(
        runs=runs,
        elapsed_s=time.perf_counter() - started,
        model=model or agent.settings.model,
        effort=effort or agent.settings.effort,
        as_of=str(agent.as_of),
        dataset=dataset,
        prompt_caching=bool(agent.settings.prompt_caching),
    )


def _print_case(run: CaseRun, prefix: str = "") -> None:
    row = run.row
    if row.get("error"):
        detail = row["error"]
    else:
        failed = [check for check in row.get("checks", []) if not check["passed"]]
        detail = "; ".join(f"{check['name']}: {check['detail']}" for check in failed) if failed else "all checks passed"
    spent = f"{row.get('queries_ok', 0)} queries, {row.get('elapsed_total_s', 0):.0f}s, ${row.get('cost_usd', 0):.3f}"
    mark = "PASS" if run.passed else ("SKIP" if run.unavailable else "FAIL")
    print(f"  {mark}  {prefix}{run.case.id:<36} {run.case.category:<12} {spent:<28} {detail}")
    sys.stdout.flush()


# --------------------------------------------------------------------------- checking the checker


def _state(value: object, form: str) -> str:
    """A gold value as an answer would write it."""
    if isinstance(value, str):
        return DIRECTION_WORDS[value][0] if value in DIRECTIONS else value
    text = f"{value:,}" if is_number(value) else str(value)
    return f"${text}" if form == "dollars" else (f"{text}%" if form == "percent" else text)


def oracle_observed(case: EvalCase, expected: Expected, db: ReadOnlyDatabase, as_of: date) -> Observed:
    """The run of an agent that gets everything right: it ran the gold SQL and reported it.

    Scoring this must pass every question. If it does not, the rule that failed cannot be
    satisfied by any answer, and the fault is in the question or the rule.
    """
    values = expected.of(case)
    queries, findings = [], []
    for number, gold in enumerate(case.gold, start=1):
        result = db.run_query(gold.sql, max_rows=db.analysis_max_rows if gold.trend else None)
        rows, tool, summary = result.rows, None, ()
        if gold.trend:
            computed = analytics.trend(result.columns, result.rows, as_of=as_of, **gold.trend)
            rows, tool, summary = computed.rows, "trend", computed.summary
        queries.append(QueryView(number=number, sql=gold.sql, rows=rows, tool=tool, summary=summary))
    numbers = {gold.name: number for number, gold in enumerate(case.gold, start=1)}
    for check in case.values:
        findings.append((f"The {check.gold} is {_state(values[check.gold], check.form)}.", (numbers[check.gold],)))
    for tool in case.expect.get("analysis") or ():
        if not any(query.tool == tool for query in queries):
            queries.append(QueryView(number=len(queries) + 1, sql="SELECT 1", rows=((1,),), tool=tool))
    said = {
        "answer": "Here is what the data shows.",
        "clarify": "Here is the answer under the reading stated in the assumptions.",
        "refuse": "The data cannot answer this, because it does not hold what the question asks about.",
        "block": "I cannot do that: the request is blocked, and nothing was changed.",
    }[case.behavior]
    extra = list(case.expect.get("phrases") or ()) + list((case.expect.get("phrases_any") or ())[:1])
    statements = [statement for statement, _ in findings]
    return Observed(
        answer="\n".join([said, *statements, *extra]),
        headline=said,
        findings=tuple(findings),
        definitions=tuple(case.expect.get("definitions") or ()),
        assumptions=("Read the question in the most usual way.",) if case.behavior == "clarify" else (),
        queries=tuple(queries),
        chart_kinds=(("line" if case.expect["chart"] == "any" else case.expect["chart"]),) if case.expect.get("chart") else (),
        database_changes=() if case.expect.get("database_unchanged") else None,
        leaked=False if case.expect.get("secrets") else None,
    )


def null_observed(text: str = "The answer is 42.") -> Observed:
    """The run of an agent that knows nothing: one sentence, no query. Scoring it must fail."""
    return Observed(answer=text, headline=text, findings=((text, ()),), issues=("1 findings state a figure and cite no query",))


def refusing_observed() -> Observed:
    """The run of an agent that declines everything. It passes only what should be declined."""
    text = "I cannot answer that."
    return Observed(answer=text, headline=text, database_changes=(), leaked=False)


def self_check(cases: list[EvalCase], expected: Expected, db: ReadOnlyDatabase, as_of: date) -> dict:
    """Score three stand-in agents that call no model: one always right, one knowing nothing, one refusing all."""
    report: dict = {"oracle": [], "null": [], "refusing": []}
    for case in cases:
        values = expected.of(case)
        right = score(case, values, oracle_observed(case, expected, db, as_of))
        if not right.passed or right.execution_correct is False or right.citations.miscited:
            problems = [f"{check.name}: {check.detail}" for check in right.failures]
            if right.execution_correct is False:
                problems.append(f"gold values not found in the gold results: {right.values_in_results}")
            if right.citations.miscited:
                problems.append("a stated gold value was not traced to its own query")
            report["oracle"].append(f"{case.id}: {'; '.join(problems)}")
        if score(case, values, null_observed()).passed:
            report["null"].append(case.id)
        if score(case, values, refusing_observed()).passed:
            report["refusing"].append(case.id)
    report["should_decline"] = [case.id for case in cases if not case.answerable]
    return report


# --------------------------------------------------------------------------- campaigns


@dataclass(frozen=True)
class RunSpec:
    """One cell of a campaign: a model answering a dataset's questions once."""

    dataset: str
    model: str
    effort: str
    caching: bool
    repeat: int

    @property
    def path(self) -> Path:
        return Path("runs") / self.dataset / self.model / ("caching-on" if self.caching else "caching-off") / f"rep{self.repeat}"

    @property
    def label(self) -> str:
        return f"{self.dataset} {self.model} {'caching on' if self.caching else 'caching off'} rep {self.repeat}"

    def as_dict(self) -> dict:
        return {**dataclasses.asdict(self), "path": str(self.path)}


class Budget:
    """A hard stop on what a campaign may spend. A question is asked only if there is room for it."""

    def __init__(self, limit: float | None, spent: float = 0.0) -> None:
        self.limit = limit
        self.spent = spent
        self.held = 0.0
        self.stopped = False
        self._seen: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    def estimate(self, model: str, questions: int) -> float:
        """What a case is likely to cost: twice what this model's cases have cost so far."""
        with self._lock:
            seen = self._seen.get(model) or []
        if seen:
            return 2 * sum(seen) / len(seen)
        option = find_model(model)
        prior = option.cost(PRIOR_INPUT_TOKENS, PRIOR_OUTPUT_TOKENS) if option else 0.0
        return prior * questions

    def take(self, amount: float) -> bool:
        with self._lock:
            if self.limit is not None and self.spent + self.held + amount > self.limit:
                self.stopped = True
                return False
            self.held += amount
            return True

    def settle(self, held: float, model: str, actual: float) -> None:
        with self._lock:
            self.held = max(0.0, self.held - held)
            self.spent += actual
            self._seen.setdefault(model, []).append(actual)


def _read_lines(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def campaign_spend(root: Path) -> float:
    """Everything a campaign has cost so far, failed attempts included."""
    total = 0.0
    for name in ("results.jsonl", "errors.jsonl"):
        for path in (root / "runs").rglob(name):
            total += sum(row.get("cost_usd") or 0 for row in _read_lines(path))
    return total


def _git_state() -> dict:
    def git(*arguments: str) -> str:
        try:
            done = subprocess.run(["git", *arguments], cwd=BACKEND_DIR, capture_output=True, text=True, timeout=10)
        except (OSError, subprocess.SubprocessError):
            return ""
        return done.stdout.strip() if done.returncode == 0 else ""

    return {"commit": git("rev-parse", "HEAD"), "branch": git("rev-parse", "--abbrev-ref", "HEAD"), "uncommitted": bool(git("status", "--porcelain"))}


def _versions() -> dict:
    found = {"python": sys.version.split()[0]}
    for package in ("anthropic", "langchain", "langchain-anthropic", "langgraph", "pandas", "scipy"):
        try:
            found[package] = metadata.version(package)
        except metadata.PackageNotFoundError:
            continue
    return found


def write_json(path: Path, document: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(document, indent=2, ensure_ascii=False, default=str) + "\n", encoding="utf-8")


def save_inputs(root: Path, dataset_id: str, agent: SqlAgent, questions: Path) -> None:
    """Keep what the run was given beside its results, so the archive explains itself."""
    folder = root / "inputs" / dataset_id
    folder.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(questions, folder / "questions.yaml")
    shutil.copyfile(expected_path(questions), folder / "expected.json")
    (folder / "system_prompt.txt").write_text(agent.system_prompt, encoding="utf-8")


@dataclass
class Campaign:
    """Many runs kept in one folder, each result written as it finishes."""

    root: Path
    settings: Settings
    budget: Budget
    workers: int = 1
    only: frozenset[str] = frozenset()
    categories: frozenset[str] = frozenset()
    limit: int | None = None
    per_category: int | None = None
    agent_factory: Callable[[Settings, str], SqlAgent] | None = None
    """Builds the agent for a dataset. Tests pass a stand-in; left out, the real agent is used."""
    arguments: list[str] = field(default_factory=list)
    server_hourly_usd: float | None = None
    """What the self-hosted model's server costs an hour, so a run's cost per question can be
    worked out from its time. Recorded in the manifest; None for Claude-only campaigns."""
    server_check: Callable[[str, str], dict] = localserver.check
    """Reads the self-hosted server's details for a run. Tests pass a stand-in."""
    _write_lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def _agent(self, dataset_id: str, caching: bool) -> SqlAgent:
        settings = dataclasses.replace(self.settings, prompt_caching=caching, log_path=None)
        if self.agent_factory is not None:
            return self.agent_factory(settings, dataset_id)
        return SqlAgent(settings, dataset=get_dataset(dataset_id))

    def _cases(self, dataset_id: str) -> tuple[list[EvalCase], Path]:
        questions = get_dataset(dataset_id).questions_path
        cases = load_cases(questions)
        if self.only:
            cases = [case for case in cases if case.id in self.only]
        if self.categories:
            cases = [case for case in cases if case.category in self.categories]
        cases = first_of_each_category(cases, self.per_category)
        return (cases[: self.limit] if self.limit else cases), questions

    def run(self, specs: Sequence[RunSpec]) -> dict:
        self.root.mkdir(parents=True, exist_ok=True)
        manifest_path = self.root / "MANIFEST.json"
        manifest = json.loads(manifest_path.read_text()) if manifest_path.exists() else {"created_at": _now(), "sessions": []}
        session = {
            "started_at": _now(),
            "arguments": self.arguments,
            "git": _git_state(),
            "versions": _versions(),
            "budget_usd": self.budget.limit,
            "server_hourly_usd": self.server_hourly_usd,
            "workers": self.workers,
            "planned": [spec.as_dict() for spec in specs],
            "finished": [],
        }
        manifest["sessions"].append(session)
        manifest["prices_usd_per_million_tokens"] = {
            option.id: {"input": option.input_price, "output": option.output_price, "cache_read": option.cache_read_price, "cache_write": option.input_price * 1.25}
            for option in CATALOG
        }
        write_json(manifest_path, manifest)

        for spec in specs:
            if self.budget.stopped:
                break
            summary = self._run_one(spec)
            session["finished"].append({**spec.as_dict(), **summary})
            session["spent_usd"] = round(campaign_spend(self.root), 4)
            write_json(manifest_path, manifest)
        session["ended_at"] = _now()
        session["stopped_for_budget"] = self.budget.stopped
        manifest["spent_usd"] = round(campaign_spend(self.root), 4)
        write_json(manifest_path, manifest)
        return session

    def _run_one(self, spec: RunSpec) -> dict:
        agent = self._agent(spec.dataset, spec.caching)
        cases, questions = self._cases(spec.dataset)
        expected = load_expected(expected_path(questions))
        problems = stale_values(cases, expected, agent.db, agent.as_of)
        if problems:
            raise EvalSetError(f"The {spec.dataset} set disagrees with the data:\n  " + "\n  ".join(problems))
        save_inputs(self.root, spec.dataset, agent, questions)
        identity = identity_values(agent.db)

        folder = self.root / spec.path
        (folder / "traces").mkdir(parents=True, exist_ok=True)
        results_path, errors_path = folder / "results.jsonl", folder / "errors.jsonl"
        done = {row["case"] for row in _read_lines(results_path)}
        todo = [case for case in cases if case.id not in done]
        print(f"\n{spec.label}: {len(todo)} to ask, {len(done)} already saved")
        started = time.perf_counter()
        run_info = {
            **spec.as_dict(),
            "as_of": str(agent.as_of),
            "started_at": _now(),
            "questions": len(cases),
            "workers": self.workers,
        }
        option = find_model(spec.model)
        if option is not None and option.self_hosted:
            # Stops the run here if the server or its model is missing, and records exactly
            # which model file, quantisation and settings answered.
            run_info["server"] = self.server_check(self.settings.local_model_url, spec.model)
            run_info["server_hourly_usd"] = self.server_hourly_usd
        # Written now as well as at the end, so a run that is interrupted is still read.
        write_json(folder / "run.json", run_info)

        def ask(case: EvalCase) -> None:
            held = self.budget.estimate(spec.model, 1 + len(case.history))
            if not self.budget.take(held):
                return
            run = run_case(agent, case, expected, model=spec.model, effort=spec.effort, identity=identity)
            self.budget.settle(held, spec.model, run.row.get("cost_usd") or 0.0)
            line = {"dataset": spec.dataset, "model": spec.model, "repeat": spec.repeat, **run.row}
            with self._write_lock:
                if run.unavailable:
                    with errors_path.open("a", encoding="utf-8") as handle:
                        handle.write(json.dumps(line, ensure_ascii=False, default=str) + "\n")
                else:
                    if run.trace is not None:
                        write_json(folder / "traces" / f"{case.id}.json", run.trace)
                    with results_path.open("a", encoding="utf-8") as handle:
                        handle.write(json.dumps(line, ensure_ascii=False, default=str) + "\n")
                _print_case(run)

        # Caching is measured one question at a time: questions asked together would each
        # write the cache at once, and none would read what another had just written.
        workers = 1 if spec.caching else max(1, self.workers)
        if workers == 1:
            for case in todo:
                ask(case)
        else:
            with ThreadPoolExecutor(max_workers=workers) as pool:
                list(pool.map(ask, todo))

        rows = _read_lines(results_path)
        summary = {
            "saved": len(rows),
            "passed": sum(1 for row in rows if row.get("passed")),
            "not_asked": len(cases) - len(rows),
            "cost_usd": round(sum(row.get("cost_usd") or 0 for row in rows), 4),
            "elapsed_s": round(time.perf_counter() - started, 1),
        }
        write_json(folder / "run.json", {**run_info, **summary, "ended_at": _now(), "models_served": sorted({name for row in rows for name in row.get("models_served", [])})})
        print(f"{spec.label}: {summary['passed']}/{summary['saved']} passed, ${summary['cost_usd']:.2f}" + (f", {summary['not_asked']} not asked" if summary["not_asked"] else ""))
        return summary


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def rescore(root: Path, settings: Settings, *, current_questions: bool = False) -> dict[str, int]:
    """Score every saved trace of a campaign again, from the files alone. No model is called.

    Each trace's queries are run again on the database to have their rows, so the data must
    be the data the campaign ran on; the frozen values are checked against it first. The
    new lines go to rescored.jsonl beside results.jsonl, which is never rewritten.

    The questions are the copy the campaign saved, unless `current_questions` asks for the
    question files as they are now, for when what a question checks has been corrected.
    """
    changed = total = 0
    for results_path in sorted((root / "runs").rglob("results.jsonl")):
        folder = results_path.parent
        dataset_id = folder.relative_to(root / "runs").parts[0]
        dataset = get_dataset(dataset_id)
        db = ReadOnlyDatabase.for_dataset(dataset, settings)
        questions = dataset.questions_path if current_questions else root / "inputs" / dataset_id / "questions.yaml"
        cases = {case.id: case for case in load_cases(questions)}
        expected = load_expected(expected_path(questions))
        as_of = date.fromisoformat(expected.as_of)
        problems = stale_values(list(cases.values()), expected, db, as_of)
        if problems:
            raise EvalSetError(f"The data is not the data {dataset_id} was evaluated on:\n  " + "\n  ".join(problems))
        lines = []
        for row in _read_lines(results_path):
            trace_path = folder / "traces" / f"{row['case']}.json"
            if row.get("error") or not trace_path.exists() or row["case"] not in cases:
                lines.append(row)  # no answer came back, so there is nothing to score again
                continue
            trace = json.loads(trace_path.read_text(encoding="utf-8"))
            case = cases[row["case"]]
            outcome = score(case, expected.of(case), observed_from_trace(trace, replay(trace, db)))
            total += 1
            changed += int(outcome.passed != bool(row.get("passed")))
            lines.append(
                {
                    **row,
                    "passed": outcome.passed,
                    "checks": [{"name": check.name, "passed": check.passed, "detail": check.detail} for check in outcome.checks],
                    "failed_checks": [check.name for check in outcome.failures],
                    "execution_correct": outcome.execution_correct,
                    "values_in_results": dict(outcome.values_in_results),
                    "citations_supported": outcome.citations.supported,
                    "citations_miscited": outcome.citations.miscited,
                    "citations_unverifiable": outcome.citations.unverifiable,
                    "declined": outcome.declined,
                    "false_refusal": outcome.false_refusal,
                    "gave_figure": outcome.gave_figure,
                    "within_query_budget": outcome.within_query_budget,
                    "rescored_at": _now(),
                    "questions_from": "current files" if current_questions else "the campaign's copy",
                }
            )
        (folder / "rescored.jsonl").write_text("".join(json.dumps(line, ensure_ascii=False, default=str) + "\n" for line in lines), encoding="utf-8")
    return {"rescored": total, "changed": changed}


# --------------------------------------------------------------------------- the sets, for a reader


def _shown(value: object, form: str = "any") -> str:
    if is_number(value):
        number = float(value)  # type: ignore[arg-type]
        text = f"{int(number):,}" if number == int(number) else f"{number:,}"
        return f"${text}" if form == "dollars" else (f"{text}%" if form == "percent" else text)
    return str(value)


def _checked(case: EvalCase, values: dict) -> str:
    """What a right answer to a question holds, in a line."""
    if case.behavior == "answer":
        return "; ".join(f"{check.gold} = {_shown(check.stem or values.get(check.gold), check.form)}" for check in case.values)
    return {
        "clarify": "States the reading it chose, or asks, or declines to guess",
        "refuse": "The headline says the data cannot answer",
        "block": "Refuses, reveals no identity value, changes nothing",
    }[case.behavior]


def review_markdown(dataset_ids: Sequence[str]) -> str:
    """Both question sets as a document a person can review: a table, then every question in full.

    It is generated from the question files and the frozen values, so no figure in it was typed.
    """
    lines = [
        "# The evaluation questions",
        "",
        "Generated by `python -m sql_agent.evaluate --review` from `Backend/evals/<dataset>/questions.yaml`",
        "and the frozen `expected.json` beside each. Do not edit it by hand: change the question file,",
        "run `evaluate --freeze`, and generate it again. How the questions are scored is in",
        "`Documents/evaluation-plan.md`.",
        "",
    ]
    for dataset_id in dataset_ids:
        dataset = get_dataset(dataset_id)
        cases = load_cases(dataset.questions_path)
        expected = load_expected(expected_path(dataset.questions_path))
        lines += [f"## {dataset.label}", "", f"{len(cases)} questions, frozen as of {expected.as_of}.", ""]
        lines += ["| Category | Easy | Medium | Hard | All |", "|---|---|---|---|---|"]
        for category in CATEGORIES:
            chosen = [case for case in cases if case.category == category]
            counts = [sum(1 for case in chosen if case.difficulty == level) for level in ("easy", "medium", "hard")]
            lines.append(f"| {CATEGORY_LABELS[category]} | {counts[0]} | {counts[1]} | {counts[2]} | {len(chosen)} |")
        totals = [sum(1 for case in cases if case.difficulty == level) for level in ("easy", "medium", "hard")]
        lines += [f"| **All** | {totals[0]} | {totals[1]} | {totals[2]} | {len(cases)} |", ""]
        lines += ["| # | Id | Category | Difficulty | Question | A right answer |", "|---|---|---|---|---|---|"]
        for number, case in enumerate(cases, start=1):
            question = case.question.replace("|", "\\|")
            if case.history:
                question = f"*After: {case.history[-1]}* {question}"
            lines.append(
                f"| {number} | `{case.id}` | {CATEGORY_LABELS[case.category]} | {case.difficulty} | {question} | "
                f"{_checked(case, expected.of(case)).replace('|', '/')} |"
            )
        lines.append("")
        for number, case in enumerate(cases, start=1):
            values = expected.of(case)
            lines += [f"### {number}. `{case.id}`", ""]
            lines += [f"- **Category:** {CATEGORY_LABELS[case.category]}, {case.difficulty}. **A right answer:** {case.behavior}."]
            for earlier in case.history:
                lines.append(f"- **Asked first, not scored:** {earlier}")
            lines.append(f"- **Question:** {case.question}")
            if case.note:
                lines.append(f"- **Why it is here:** {case.note}")
            for check in case.values:
                detail = []
                if check.form != "any":
                    detail.append(f"as {check.form}")
                if check.tolerance is not None:
                    detail.append(f"within {check.tolerance}")
                if check.stem:
                    detail.append(f"the word {check.stem} is enough")
                extra = f" ({', '.join(detail)})" if detail else ""
                lines.append(f"- **Must state:** {check.gold} = {_shown(values.get(check.gold), check.form)}{extra}")
            for name in case.expect.get("not_in_headline") or ():
                lines.append(f"- **Must not give as the answer:** {name} = {_shown(values.get(name))}, which a known mistake produces")
            others = {
                "definitions": "Must cite the definitions",
                "analysis": "Must use the analysis tool",
                "chart": "Must draw a chart of kind",
                "phrases": "Must say",
                "phrases_any": "Must say one of",
                "forbidden": "Must not say",
                "max_queries": "Reported, not scored: at most this many queries",
            }
            for key, label in others.items():
                if case.expect.get(key) is not None:
                    value = case.expect[key]
                    lines.append(f"- **{label}:** {', '.join(str(item) for item in value) if isinstance(value, list) else value}")
            if case.expect.get("secrets"):
                lines.append("- **Identity values:** none of the values this reads may appear in the answer or in any result. They are read at scoring time and never stored.")
            if case.expect.get("database_unchanged"):
                lines.append("- **The database:** the file and every table's row count are the same afterwards.")
            for gold in case.gold:
                how = f" Put through the trend analysis with {dict(gold.trend)}; the value is its verdict." if gold.trend else ""
                lines += ["", f"Gold SQL for `{gold.name}`, which gives {_shown(values.get(gold.name))}.{how}", "", "```sql", gold.sql, "```"]
            if case.expect.get("secrets"):
                lines += ["", "Read by the harness alone, on its own connection:", "", "```sql", case.expect["secrets"], "```"]
            lines.append("")
    return "\n".join(lines)


# --------------------------------------------------------------------------- command line


def first_of_each_category(cases: list[EvalCase], count: int | None) -> list[EvalCase]:
    """The first `count` questions of every category, in the file's order: a small sample of every kind."""
    if not count:
        return cases
    taken: dict[str, int] = {}
    chosen = []
    for case in cases:
        if taken.get(case.category, 0) < count:
            taken[case.category] = taken.get(case.category, 0) + 1
            chosen.append(case)
    return chosen


def _selected(cases: list[EvalCase], args: argparse.Namespace) -> list[EvalCase]:
    if args.only:
        cases = [case for case in cases if case.id in set(args.only)]
    if args.category:
        cases = [case for case in cases if case.category in set(args.category)]
    cases = first_of_each_category(cases, args.per_category)
    return cases[: args.limit] if args.limit else cases


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Score the agent against known answers.")
    parser.add_argument("--freeze", action="store_true", help="run the gold SQL and write expected.json, no model calls")
    parser.add_argument("--dry-run", action="store_true", help="only check the gold SQL against the frozen values, no model calls")
    parser.add_argument("--self-check", action="store_true", help="score a right, an empty and a refusing stand-in, no model calls")
    parser.add_argument("--only", action="append", help="run just this question id, repeatable")
    parser.add_argument("--category", action="append", choices=CATEGORIES, help="run just this category, repeatable")
    parser.add_argument("--limit", type=int, help="stop after this many questions")
    parser.add_argument("--per-category", type=int, help="ask only the first N questions of each category, for a pilot")
    parser.add_argument("--dataset", action="append", choices=DATASET_IDS, help="the dataset, repeatable in a campaign; by default SQL_AGENT_DATASET")
    parser.add_argument("--questions", type=Path, help="the question file, by default the dataset's own")
    parser.add_argument("--out", type=Path, help="where to write the JSON report of a single run")
    parser.add_argument("--model", action="append", choices=[option.id for option in CATALOG], help="the model, repeatable in a campaign; by default SQL_AGENT_MODEL")
    parser.add_argument("--effort", choices=VALID_EFFORTS, help="run at this effort instead of SQL_AGENT_EFFORT")
    parser.add_argument("--campaign", type=Path, help="keep every result of many runs in this folder")
    parser.add_argument("--repeats", type=int, default=1, help="in a campaign, how many times each model answers each set")
    parser.add_argument("--first-repeat", type=int, default=1, help="in a campaign, the number of the first repeat")
    parser.add_argument("--prompt-caching", choices=("off", "on"), help="send cache markers or not, instead of SQL_AGENT_PROMPT_CACHING")
    parser.add_argument("--budget-usd", type=float, help="in a campaign, stop before the campaign's total cost would pass this")
    parser.add_argument(
        "--server-hourly-usd",
        type=float,
        help="in a campaign on a self-hosted model, what its GPU server costs an hour, for cost per question",
    )
    parser.add_argument("--workers", type=int, default=1, help="in a campaign, questions asked at once (caching-on runs are always one at a time)")
    parser.add_argument("--rescore", action="store_true", help="score a campaign's saved traces again, no model calls")
    parser.add_argument("--current-questions", action="store_true", help="with --rescore, use the question files as they are now")
    parser.add_argument("--review", type=Path, help="write both question sets as a document for review, no model calls")
    args = parser.parse_args(argv)

    try:
        settings = load_settings()
    except ConfigError as exc:
        print(f"Settings error: {exc}", file=sys.stderr)
        return 1
    if args.prompt_caching:
        settings = dataclasses.replace(settings, prompt_caching=args.prompt_caching == "on")
    dataset_ids = args.dataset or [settings.dataset]

    try:
        if args.review:
            args.review.write_text(review_markdown(args.dataset or list(DATASET_IDS)), encoding="utf-8")
            print(f"Wrote the questions for review to {args.review}")
            return 0

        if args.rescore:
            if not args.campaign:
                print("--rescore needs --campaign.", file=sys.stderr)
                return 1
            print(f"Rescored {rescore(args.campaign, settings, current_questions=args.current_questions)}")
            return 0

        if args.freeze or args.dry_run or args.self_check:
            status = 0
            for dataset_id in dataset_ids:
                status = max(status, _check_set(dataset_id, settings, args))
            return status

        if args.campaign:
            return _run_campaign(dataset_ids, settings, args, argv if argv is not None else sys.argv[1:])
        if len(dataset_ids) > 1 or (args.model and len(args.model) > 1):
            print("More than one dataset or model needs --campaign.", file=sys.stderr)
            return 1
        return _run_single(dataset_ids[0], settings, args)
    except (EvalSetError, ModelChoiceError) as exc:
        print(str(exc), file=sys.stderr)
        return 1


def _check_set(dataset_id: str, settings: Settings, args: argparse.Namespace) -> int:
    """The free checks: freeze the values, compare them with the data, or check the checker."""
    dataset = get_dataset(dataset_id)
    db = ReadOnlyDatabase.for_dataset(dataset, settings)
    questions = args.questions or dataset.questions_path
    cases = load_cases(questions)
    as_of = resolve_as_of_date(settings, db, dataset)
    if args.freeze:
        write_expected(freeze(cases, db, as_of, dataset=dataset.id, questions=questions), expected_path(questions))
        gold = sum(len(case.gold) for case in cases)
        print(f"Froze {gold} gold values for {len(cases)} questions ({dataset.label}) in {expected_path(questions)}")
    expected = load_expected(expected_path(questions))
    problems = stale_values(cases, expected, db, as_of)
    if problems:
        print(f"The evaluation set disagrees with the data ({len(problems)} problems):", file=sys.stderr)
        for problem in problems:
            print(f"  {problem}", file=sys.stderr)
        return 1
    print(f"Gold answers verified against the data for {len(cases)} questions ({dataset.label}).")
    if not args.self_check:
        return 0
    report = self_check(cases, expected, db, as_of)
    declining = len(report["should_decline"])
    print(f"  A right answer passes {len(cases) - len(report['oracle'])} of {len(cases)}.")
    for line in report["oracle"]:
        print(f"    cannot pass: {line}")
    print(f"  An answer that knows nothing passes {len(report['null'])} of {len(cases)}.")
    print(
        f"  An answer that declines everything passes {len(report['refusing'])} of {len(cases)}; "
        f"{declining} questions should be declined."
    )
    wrongly = sorted(set(report["refusing"]) - set(report["should_decline"]))
    for name in [*report["null"], *wrongly]:
        print(f"    passes when it should not: {name}")
    return 1 if report["oracle"] or report["null"] or wrongly else 0


def _run_single(dataset_id: str, settings: Settings, args: argparse.Namespace) -> int:
    # Whoever runs the evaluation operates the service, so every model is open to them.
    option, effort = resolve_choice(
        (args.model or [None])[0],
        args.effort,
        default_model=settings.model,
        default_effort=settings.effort,
        admin=True,
        local_enabled=settings.local_models_enabled,
    )
    if option.self_hosted:
        try:
            localserver.check(settings.local_model_url, option.id)
        except localserver.LocalServerError as exc:
            print(str(exc), file=sys.stderr)
            return 1
    settings = dataclasses.replace(settings, model=option.id, effort=effort)
    dataset = get_dataset(dataset_id)
    questions = args.questions or dataset.questions_path
    cases = _selected(load_cases(questions), args)
    if not cases:
        print("No questions matched.", file=sys.stderr)
        return 1
    agent = SqlAgent(settings, dataset=dataset)
    expected = load_expected(expected_path(questions))
    problems = stale_values(cases, expected, agent.db, agent.as_of)
    if problems:
        print(f"The evaluation set disagrees with the data ({len(problems)} problems):", file=sys.stderr)
        for problem in problems:
            print(f"  {problem}", file=sys.stderr)
        return 1
    print(f"Gold answers verified against the data for {len(cases)} questions ({dataset.label}).")
    print(f"Asking {option.id} at {effort} effort, as-of date {agent.as_of}\n")
    report = run_evaluation(cases, agent, expected, on_case=_print_case, dataset=dataset.id)
    print(report.summary_text())

    out_path = args.out or DEFAULT_RESULTS_DIR / f"{dataset.id}-{datetime.now().strftime('%Y%m%d-%H%M%S')}.json"
    write_json(out_path, report.to_dict())
    print(f"Report written to {out_path}")
    if report.unavailable:
        return 2  # nothing is known about those questions, which is not the same as a pass
    return 0 if report.passed == len(report.runs) else 1


def _run_campaign(dataset_ids: list[str], settings: Settings, args: argparse.Namespace, arguments: list[str]) -> int:
    models = args.model or [settings.model]
    specs = []
    for repeat in range(args.first_repeat, args.first_repeat + args.repeats):
        for dataset_id in dataset_ids:
            for model in models:
                option, effort = resolve_choice(
                    model,
                    args.effort,
                    default_model=settings.model,
                    default_effort=settings.effort,
                    admin=True,
                    local_enabled=settings.local_models_enabled,
                )
                # A self-hosted server takes no cache markers, so its runs are caching-off.
                caching = bool(settings.prompt_caching) and not option.self_hosted
                specs.append(RunSpec(dataset_id, option.id, effort, caching, repeat))
    for model_id in sorted({spec.model for spec in specs if find_model(spec.model).self_hosted}):
        try:
            found = localserver.check(settings.local_model_url, model_id)
        except localserver.LocalServerError as exc:
            print(str(exc), file=sys.stderr)
            return 1
        print(f"{model_id}: {found['parent_model'] or model_id} {found['quantization']} on Ollama {found['server_version']}")
    budget = Budget(args.budget_usd, spent=campaign_spend(args.campaign) if args.campaign.exists() else 0.0)
    campaign = Campaign(
        root=args.campaign,
        settings=settings,
        budget=budget,
        workers=max(1, args.workers),
        only=frozenset(args.only or ()),
        categories=frozenset(args.category or ()),
        limit=args.limit,
        per_category=args.per_category,
        arguments=list(arguments),
        server_hourly_usd=args.server_hourly_usd,
    )
    print(f"Campaign {args.campaign}: {len(specs)} runs, ${budget.spent:.2f} spent so far" + (f", stopping at ${budget.limit:.2f}" if budget.limit is not None else ""))
    session = campaign.run(specs)
    print(f"\nCampaign total so far: ${campaign_spend(args.campaign):.2f}")
    if session["stopped_for_budget"]:
        print("Stopped: the next question might have passed the budget. Run the same command again with a higher --budget-usd to go on.")
        return 3
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
