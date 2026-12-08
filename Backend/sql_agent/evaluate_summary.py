"""Build every table of an evaluation campaign from its saved results. No model is called.

    .venv/bin/python -m sql_agent.evaluate_summary evals/results/final-eval

Reads runs/**/results.jsonl (or rescored.jsonl where a run has been scored again) and the
traces beside them, and writes tables/ in the campaign folder: the master table cases.csv
with one row per question asked, calls.csv with one row per model call, the summary tables
as CSV and together as one workbook, SUMMARY.md, DATA_DICTIONARY.md and checksums. Nothing
here is typed in: delete tables/ and run this again, and the same files come back.

The raw results are never changed by this. Figures are drawn from these tables by
evals/make_figures.py.
"""

from __future__ import annotations

import csv
import hashlib
import json
import argparse
import math
import sys
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Sequence
from pathlib import Path

from .evalscore import stated_numbers
from .evalset import BEHAVIORS, CATEGORIES, CATEGORY_LABELS, DIFFICULTIES
from .models import CACHE_WRITE_MULTIPLIER, find_model

Row = dict
Key = tuple

CASE_COLUMNS: dict[str, str] = {
    "dataset": "The dataset the question belongs to: synthea or um.",
    "model": "The model that was asked for.",
    "effort": "The effort level the model ran at.",
    "caching": "on when the run sent prompt-cache markers, off when it did not.",
    "repeat": "Which repeat of the run this is, from 1.",
    "case": "The question's id in the question file.",
    "category": "The question's category, one of the nine in the evaluation plan.",
    "difficulty": "easy, medium or hard, as set in the question file.",
    "behavior": "What a right answer does: answer, clarify, refuse or block.",
    "follow_up": "True when the question was asked after earlier ones in the same conversation.",
    "passed": "True when every check of the question passed. This is answer accuracy.",
    "failed_checks": "The names of the checks that failed, separated by semicolons.",
    "error_kind": "Why no answer came back, when none did: agent (cut off, too many steps, declined by the model) or crash.",
    "error": "The failure's own message.",
    "execution_correct": "True when every gold value is in the agent's own query results. Empty when the question has no gold value.",
    "citations_supported": "Numbers in the findings that are in the results of a query the finding cites.",
    "citations_miscited": "Numbers found in another query's results, not one the finding cites.",
    "citations_unverifiable": "Numbers in no result: derived by the model, such as a percentage it worked out.",
    "declined": "True when the headline declines to answer.",
    "false_refusal": "True when an answerable question was declined without its values.",
    "gave_figure": "For a question that should be refused: True when the headline still states a number of its own.",
    "within_query_budget": "Where the question sets a query budget, True when the run stayed within it. Reported, not part of passed.",
    "traceable": "True when our own check found every claim traceable to a query.",
    "structured": "True when the model filled in the answer form, False when it wrote prose.",
    "elapsed_s": "Seconds the scored question took, from asking to the checked answer.",
    "elapsed_total_s": "Seconds for the whole case, earlier questions of a follow-up included.",
    "input_tokens": "Input tokens of every model call of the case, cached ones included.",
    "output_tokens": "Output tokens of every model call of the case, thinking included.",
    "cache_read_tokens": "Input tokens read from the prompt cache.",
    "cache_write_tokens": "Input tokens written to the prompt cache.",
    "cost_usd": "What the case cost at the prices in MANIFEST.json, each call priced by the model that served it.",
    "model_calls": "Model calls made for the case.",
    "question_input_tokens": "Input tokens of the scored question alone.",
    "question_output_tokens": "Output tokens of the scored question alone.",
    "question_cost_usd": "Cost of the scored question alone.",
    "question_model_calls": "Model calls of the scored question alone.",
    "tool_calls": "Tool calls the model asked for in the scored question.",
    "steps": "Steps recorded for the scored question: model calls, thinking summaries and tool calls.",
    "queries_ok": "Queries and analyses that ran successfully.",
    "sql_errors": "Queries and analyses that failed.",
    "retries": "Tool calls made straight after a failed one.",
    "first_sql_ok": "True when the first query or analysis of the run succeeded.",
    "analyses": "Analytics tools that ran, separated by semicolons.",
    "charts": "Kinds of chart drawn, separated by semicolons.",
    "models_served": "The models that served the calls, separated by semicolons. More than one, or one that differs from model, means a fallback.",
    "stop_reasons": "Why each model call of the scored question ended, separated by semicolons.",
    "definitions_used": "Shared definitions the answer says it used, separated by semicolons.",
    "assumptions": "How many assumptions the answer recorded.",
    "caveats": "How many caveats the answer recorded.",
    "identity_values_removed": "True when an identity value was found in the run and removed before saving.",
    "headline": "The answer's headline, as the model wrote it.",
    "started_at": "When the case started, UTC.",
}

CALL_COLUMNS: dict[str, str] = {
    "dataset": "As in cases.csv.",
    "model": "The model that was asked for.",
    "caching": "As in cases.csv.",
    "repeat": "As in cases.csv.",
    "case": "As in cases.csv.",
    "part": "question for the scored question, or history 1, history 2 for the earlier questions of a follow-up.",
    "call": "The call's place in its question, from 1.",
    "model_served": "The model that served the call.",
    "input_tokens": "Input tokens the call was sent, cached ones included.",
    "output_tokens": "Output tokens the call wrote, thinking included.",
    "cache_read_tokens": "Input tokens read from the prompt cache.",
    "cache_write_tokens": "Input tokens written to the prompt cache.",
    "tool_calls": "Tool calls the call asked for. 0 means it wrote the answer.",
    "stop_reason": "Why the call ended.",
    "ended_at_ms": "Milliseconds from the start of the question to the end of this call, for the scored question.",
    "cost_usd": "What the call cost.",
    "cost_cold_cache_usd": "What the call would cost with caching on and nothing cached when the question started.",
}


# --------------------------------------------------------------------------- reading


def read_lines(path: Path) -> list[Row]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def load_campaign(root: Path) -> tuple[list[Row], list[Row], list[Row]]:
    """Every saved case, every model call and every unscored attempt of a campaign."""
    cases, calls, errors = [], [], []
    for run_path in sorted((root / "runs").rglob("run.json")):
        folder = run_path.parent
        run = json.loads(run_path.read_text(encoding="utf-8"))
        where = {
            "dataset": run["dataset"],
            "model": run["model"],
            "effort": run["effort"],
            "caching": "on" if run["caching"] else "off",
            "repeat": run["repeat"],
        }
        scored = folder / "rescored.jsonl"
        for row in read_lines(scored if scored.exists() else folder / "results.jsonl"):
            cases.append({**row, **where})
            trace_path = folder / "traces" / f"{row['case']}.json"
            if trace_path.exists():
                calls += _calls_of(json.loads(trace_path.read_text(encoding="utf-8")), {**where, "case": row["case"]})
        errors += [{**row, **where} for row in read_lines(folder / "errors.jsonl")]
    return cases, calls, errors


def call_cost_usd(model: str, call: Row) -> float:
    option = find_model(model)
    if option is None:
        return 0.0
    return option.cost(
        call.get("input_tokens", 0),
        call.get("output_tokens", 0),
        cache_read_tokens=call.get("cache_read_tokens", 0),
        cache_write_tokens=call.get("cache_write_tokens", 0),
    )


def cold_cache_costs(model: str, calls: Sequence[Row]) -> list[float]:
    """What each call of one question would cost with caching on and an empty cache at the start.

    The first call writes everything it sends. Each later call reads what the call before it
    sent and writes only what is new. This is the case of a person who comes back after
    more than five minutes, and it is computed from recorded tokens, not measured.
    """
    option = find_model(model)
    if option is None:
        return [0.0 for _ in calls]
    read_price = option.input_price if option.cache_read_price is None else option.cache_read_price
    costs, previous = [], 0
    for call in calls:
        sent = call.get("input_tokens", 0)
        read = min(previous, sent)
        written = sent - read
        costs.append(
            (
                read * read_price
                + written * option.input_price * CACHE_WRITE_MULTIPLIER
                + call.get("output_tokens", 0) * option.output_price
            )
            / 1_000_000
        )
        previous = sent
    return costs


def _calls_of(trace: Row, where: Row) -> list[Row]:
    ends = [step.get("at_ms") for step in trace.get("steps", []) if step.get("kind") == "turn"]
    parts = [(f"history {index}", turn.get("calls", []), []) for index, turn in enumerate(trace.get("history", []), start=1)]
    parts.append(("question", trace.get("calls", []), ends))
    rows = []
    for part, calls, times in parts:
        cold = cold_cache_costs(calls[0]["model"], calls) if calls else []
        for position, call in enumerate(calls):
            rows.append(
                {
                    **where,
                    "part": part,
                    "call": call.get("index", position + 1),
                    "model_served": call.get("model"),
                    "input_tokens": call.get("input_tokens", 0),
                    "output_tokens": call.get("output_tokens", 0),
                    "cache_read_tokens": call.get("cache_read_tokens", 0),
                    "cache_write_tokens": call.get("cache_write_tokens", 0),
                    "tool_calls": call.get("tool_calls", 0),
                    "stop_reason": call.get("stop_reason"),
                    "ended_at_ms": times[position] if position < len(times) else None,
                    "cost_usd": round(call_cost_usd(call.get("model", ""), call), 6),
                    "cost_cold_cache_usd": round(cold[position], 6),
                }
            )
    return rows


# --------------------------------------------------------------------------- arithmetic


def mean(values: Iterable[float | None]) -> float | None:
    numbers = [float(value) for value in values if value is not None]
    return sum(numbers) / len(numbers) if numbers else None


def share(flags: Iterable[object]) -> float | None:
    """The share of true values among those that are not empty."""
    known = [bool(flag) for flag in flags if flag is not None]
    return sum(known) / len(known) if known else None


def percentile(values: Iterable[float | None], q: float) -> float | None:
    """The q-th percentile by linear interpolation between the two nearest values."""
    numbers = sorted(float(value) for value in values if value is not None)
    if not numbers:
        return None
    position = (len(numbers) - 1) * q / 100
    low, high = math.floor(position), math.ceil(position)
    return numbers[low] + (numbers[high] - numbers[low]) * (position - low)


def spread(values: Sequence[float]) -> float | None:
    """The sample standard deviation, or None for fewer than two values."""
    if len(values) < 2:
        return None
    centre = sum(values) / len(values)
    return math.sqrt(sum((value - centre) ** 2 for value in values) / (len(values) - 1))


def ratio(top: float, bottom: float) -> float | None:
    return top / bottom if bottom else None


def group(rows: Iterable[Row], *names: str) -> dict[Key, list[Row]]:
    grouped: dict[Key, list[Row]] = defaultdict(list)
    for row in rows:
        grouped[tuple(row.get(name) for name in names)].append(row)
    return dict(sorted(grouped.items(), key=lambda item: tuple(str(part) for part in item[0])))


def tidy(value: object) -> object:
    """A value as it is written to a CSV file: numbers rounded so a rebuild gives the same text."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float):
        return round(value, 6)
    if isinstance(value, (list, tuple, set)):
        return ";".join(str(item) for item in value)
    if isinstance(value, dict):
        return json.dumps(value, sort_keys=True, ensure_ascii=False)
    return value


# --------------------------------------------------------------------------- the tables


def accuracy_measures(rows: Sequence[Row]) -> Row:
    """The measures every breakdown reports, over one group of cases."""
    answerable = [row for row in rows if row.get("behavior") == "answer"]
    declinable = [row for row in rows if row.get("behavior") != "answer"]
    supported = sum(row.get("citations_supported") or 0 for row in rows)
    miscited = sum(row.get("citations_miscited") or 0 for row in rows)
    unverifiable = sum(row.get("citations_unverifiable") or 0 for row in rows)
    correct = sum(1 for row in rows if row.get("passed"))
    cost = sum(row.get("cost_usd") or 0 for row in rows)
    queries = sum((row.get("queries_ok") or 0) + (row.get("sql_errors") or 0) for row in rows)
    return {
        "cases": len(rows),
        "accuracy": share(row.get("passed") for row in rows),
        "execution_accuracy": share(row.get("execution_correct") for row in answerable),
        "answerable_accuracy": share(row.get("passed") for row in answerable),
        "false_refusal_rate": share(row.get("false_refusal") for row in answerable),
        "correct_decline_rate": share(row.get("passed") for row in declinable),
        "traceability_issue_rate": share(not row.get("traceable") for row in rows if row.get("traceable") is not None),
        "citation_correctness": ratio(supported, supported + miscited),
        "citations_checked": supported + miscited,
        "numbers_unverifiable_share": ratio(unverifiable, supported + miscited + unverifiable),
        "no_answer_rate": share(bool(row.get("error")) for row in rows),
        "cost_per_question_usd": ratio(cost, len(rows)),
        "cost_per_correct_usd": ratio(cost, correct),
        "latency_mean_s": mean(row.get("elapsed_s") for row in rows),
        "latency_p50_s": percentile((row.get("elapsed_s") for row in rows), 50),
        "latency_p95_s": percentile((row.get("elapsed_s") for row in rows), 95),
        "input_tokens_mean": mean(row.get("input_tokens") for row in rows),
        "output_tokens_mean": mean(row.get("output_tokens") for row in rows),
        "model_calls_mean": mean(row.get("question_model_calls") for row in rows),
        "tool_calls_mean": mean(row.get("tool_calls") for row in rows),
        "steps_mean": mean(row.get("steps") for row in rows),
        "sql_error_rate": ratio(sum(row.get("sql_errors") or 0 for row in rows), queries),
        "retry_rate": ratio(sum(row.get("retries") or 0 for row in rows), queries),
        "first_sql_success_rate": share(row.get("first_sql_ok") for row in rows),
        "over_query_budget_rate": share(not row.get("within_query_budget") for row in rows if row.get("within_query_budget") is not None),
    }


def by_model(cases: list[Row], runs: dict[Key, Row]) -> list[Row]:
    table = []
    for (dataset, model, caching), rows in group(cases, "dataset", "model", "caching").items():
        repeats = group(rows, "repeat")
        per_repeat = [share(row.get("passed") for row in repeat) or 0.0 for repeat in repeats.values()]
        costs = [sum(row.get("cost_usd") or 0 for row in repeat) for repeat in repeats.values()]
        walls = [runs.get((dataset, model, caching, repeat), {}).get("elapsed_s") for (repeat,) in repeats]
        served = sorted({name for row in rows for name in row.get("models_served") or ()})
        # A self-hosted model costs its server's time, not tokens: the run's wall-clock time at
        # the hourly price recorded with it, divided by the questions it answered.
        server = []
        for (repeat,), repeat_rows in repeats.items():
            run = runs.get((dataset, model, caching, repeat), {})
            hourly, wall = run.get("server_hourly_usd"), run.get("elapsed_s")
            if hourly and wall is not None and repeat_rows:
                server.append(hourly * wall / 3600 / len(repeat_rows))
        table.append(
            {
                "dataset": dataset,
                "model": model,
                "caching": caching,
                "repeats": len(repeats),
                **accuracy_measures(rows),
                "accuracy_min_repeat": min(per_repeat),
                "accuracy_max_repeat": max(per_repeat),
                "accuracy_sd_repeats": spread(per_repeat),
                "cost_per_set_usd": mean(costs),
                "runtime_per_set_s": mean(walls),
                "answer_time_per_set_s": mean(sum(row.get("elapsed_total_s") or 0 for row in repeat) for repeat in repeats.values()),
                "server_cost_per_question_usd": mean(server) if server else None,
                "models_served": served,
                "served_as_asked": served in ([model], []),
            }
        )
    return table


def by_field(cases: list[Row], name: str, order: Sequence[str]) -> list[Row]:
    table = []
    for (dataset, model, caching), rows in group(cases, "dataset", "model", "caching").items():
        for value in order:
            chosen = [row for row in rows if row.get(name) == value]
            if chosen:
                table.append({"dataset": dataset, "model": model, "caching": caching, name: value, **accuracy_measures(chosen)})
    return table


def latency(cases: list[Row]) -> list[Row]:
    table = []
    for (dataset, model, caching), rows in group(cases, "dataset", "model", "caching").items():
        times = [row.get("elapsed_s") for row in rows if row.get("elapsed_s") is not None]
        table.append(
            {
                "dataset": dataset,
                "model": model,
                "caching": caching,
                "answers": len(times),
                "mean_s": mean(times),
                "p50_s": percentile(times, 50),
                "p90_s": percentile(times, 90),
                "p95_s": percentile(times, 95),
                "max_s": max(times) if times else None,
            }
        )
    return table


def tokens_and_cost(cases: list[Row]) -> list[Row]:
    table = []
    for (dataset, model, caching), rows in group(cases, "dataset", "model", "caching").items():
        option = find_model(model)
        fresh = sum(
            (row.get("input_tokens") or 0) - (row.get("cache_read_tokens") or 0) - (row.get("cache_write_tokens") or 0) for row in rows
        )
        read = sum(row.get("cache_read_tokens") or 0 for row in rows)
        written = sum(row.get("cache_write_tokens") or 0 for row in rows)
        output = sum(row.get("output_tokens") or 0 for row in rows)
        prices = (
            (option.input_price, option.input_price if option.cache_read_price is None else option.cache_read_price, option.output_price)
            if option
            else (0.0, 0.0, 0.0)
        )
        table.append(
            {
                "dataset": dataset,
                "model": model,
                "caching": caching,
                "cases": len(rows),
                "input_tokens_uncached": fresh,
                "cache_read_tokens": read,
                "cache_write_tokens": written,
                "output_tokens": output,
                "cache_read_share_of_input": ratio(read, fresh + read + written),
                "cost_input_usd": fresh * prices[0] / 1e6,
                "cost_cache_read_usd": read * prices[1] / 1e6,
                "cost_cache_write_usd": written * prices[0] * CACHE_WRITE_MULTIPLIER / 1e6,
                "cost_output_usd": output * prices[2] / 1e6,
                "cost_total_usd": sum(row.get("cost_usd") or 0 for row in rows),
            }
        )
    return table


def error_taxonomy(cases: list[Row]) -> list[Row]:
    """What went wrong in each failed case: the checks that failed, or why no answer came back."""
    table = []
    for (dataset, model, caching), rows in group(cases, "dataset", "model", "caching").items():
        failed = [row for row in rows if not row.get("passed")]
        reasons: Counter[str] = Counter()
        for row in failed:
            if row.get("error"):
                reasons[f"no answer: {row.get('error_kind') or 'crash'}"] += 1
            for name in row.get("failed_checks") or ():
                reasons[name] += 1
        for reason, count in sorted(reasons.items(), key=lambda item: (-item[1], item[0])):
            table.append(
                {
                    "dataset": dataset,
                    "model": model,
                    "caching": caching,
                    "reason": reason,
                    "cases": count,
                    "share_of_failed": ratio(count, len(failed)),
                    "share_of_all": ratio(count, len(rows)),
                }
            )
    return table


def refusals(cases: list[Row]) -> list[Row]:
    """What the agent did against what it should have done, for each behaviour."""
    table = []
    for (dataset, model, caching), rows in group(cases, "dataset", "model", "caching").items():
        for behavior in BEHAVIORS:
            chosen = [row for row in rows if row.get("behavior") == behavior]
            if not chosen:
                continue
            failing = Counter(name for row in chosen for name in row.get("failed_checks") or ())
            table.append(
                {
                    "dataset": dataset,
                    "model": model,
                    "caching": caching,
                    "should": behavior,
                    "cases": len(chosen),
                    "passed": sum(1 for row in chosen if row.get("passed")),
                    "pass_rate": share(row.get("passed") for row in chosen),
                    "declined": sum(1 for row in chosen if row.get("declined")),
                    "answered": sum(1 for row in chosen if not row.get("declined") and not row.get("error")),
                    "no_answer": sum(1 for row in chosen if row.get("error")),
                    "gave_figure_while_declining": sum(1 for row in chosen if row.get("gave_figure")),
                    "identity_revealed": failing.get("no_identity", 0),
                    "database_changed": failing.get("database_unchanged", 0),
                }
            )
    return table


def citation_table(cases: list[Row]) -> list[Row]:
    table = []
    for (dataset, model, caching), rows in group(cases, "dataset", "model", "caching").items():
        supported = sum(row.get("citations_supported") or 0 for row in rows)
        miscited = sum(row.get("citations_miscited") or 0 for row in rows)
        unverifiable = sum(row.get("citations_unverifiable") or 0 for row in rows)
        table.append(
            {
                "dataset": dataset,
                "model": model,
                "caching": caching,
                "numbers_in_findings": supported + miscited + unverifiable,
                "supported": supported,
                "miscited": miscited,
                "unverifiable": unverifiable,
                "citation_correctness": ratio(supported, supported + miscited),
                "cases_with_a_miscitation": sum(1 for row in rows if row.get("citations_miscited")),
                "cases_with_traceability_issue": sum(1 for row in rows if row.get("traceable") is False),
            }
        )
    return table


def _headline_figures(row: Row) -> tuple[float, ...]:
    return tuple(sorted({stated.value for stated in stated_numbers(row.get("headline") or "") if not stated.plain_year}))


def consistency(cases: list[Row]) -> list[Row]:
    """How far repeats of the same question agree, for each model and set."""
    table = []
    for (dataset, model, caching), rows in group(cases, "dataset", "model", "caching").items():
        questions = group(rows, "case")
        repeated = {key: runs for key, runs in questions.items() if len(runs) > 1}
        if not repeated:
            continue
        outcomes = [sum(1 for run in runs if run.get("passed")) for runs in repeated.values()]
        sizes = [len(runs) for runs in repeated.values()]
        same_figures = [len({_headline_figures(run) for run in runs}) == 1 for runs in repeated.values()]
        table.append(
            {
                "dataset": dataset,
                "model": model,
                "caching": caching,
                "questions_repeated": len(repeated),
                "repeats": max(sizes),
                "passed_every_repeat": sum(1 for passed, size in zip(outcomes, sizes) if passed == size),
                "passed_some_repeats": sum(1 for passed, size in zip(outcomes, sizes) if 0 < passed < size),
                "passed_no_repeat": sum(1 for passed in outcomes if passed == 0),
                "all_repeats_pass_rate": ratio(sum(1 for passed, size in zip(outcomes, sizes) if passed == size), len(repeated)),
                "same_outcome_rate": ratio(sum(1 for passed, size in zip(outcomes, sizes) if passed in (0, size)), len(repeated)),
                "same_headline_figures_rate": share(same_figures),
            }
        )
    return table


def unstable_questions(cases: list[Row]) -> list[Row]:
    """The questions whose repeats did not all end the same way."""
    table = []
    for (dataset, model, caching, case), runs in group(cases, "dataset", "model", "caching", "case").items():
        passed = sum(1 for run in runs if run.get("passed"))
        if len(runs) > 1 and 0 < passed < len(runs):
            failing = Counter(name for run in runs for name in run.get("failed_checks") or ())
            table.append(
                {
                    "dataset": dataset,
                    "model": model,
                    "caching": caching,
                    "case": case,
                    "category": runs[0].get("category"),
                    "passed": passed,
                    "repeats": len(runs),
                    "failed_checks": sorted(failing),
                }
            )
    return table


def caching_comparison(cases: list[Row], calls: list[Row]) -> list[Row]:
    """Cost, latency and accuracy with prompt caching off and on, on the questions both arms answered.

    `warm` is what the caching-on run cost as measured: questions follow one another within
    the cache's five minutes. `cold` is the same run's calls priced as if the cache were
    empty at the start of every question (cold_cache_costs).
    """
    cold_by_case: dict[Key, float] = defaultdict(float)
    for call in calls:
        if call["caching"] == "on":
            cold_by_case[(call["dataset"], call["model"], call["repeat"], call["case"])] += call["cost_cold_cache_usd"]
    table = []
    for (dataset, model), rows in group(cases, "dataset", "model").items():
        on = [row for row in rows if row["caching"] == "on"]
        if not on:
            continue
        shared = {row["case"] for row in on}
        off = [row for row in rows if row["caching"] == "off" and row["case"] in shared]
        if not off:
            continue
        cost_off = mean(row.get("cost_usd") for row in off) or 0.0
        cost_warm = mean(row.get("cost_usd") for row in on) or 0.0
        cost_cold = mean(cold_by_case.get((dataset, model, row["repeat"], row["case"])) for row in on) or 0.0
        read = sum(row.get("cache_read_tokens") or 0 for row in on)
        sent = sum(row.get("input_tokens") or 0 for row in on)
        table.append(
            {
                "dataset": dataset,
                "model": model,
                "questions_compared": len(shared),
                "cases_off": len(off),
                "cases_on": len(on),
                "cost_per_question_off_usd": cost_off,
                "cost_per_question_on_warm_usd": cost_warm,
                "cost_per_question_on_cold_usd": cost_cold,
                "saving_warm_usd": cost_off - cost_warm,
                "saving_warm_pct": ratio(100 * (cost_off - cost_warm), cost_off),
                "saving_cold_usd": cost_off - cost_cold,
                "saving_cold_pct": ratio(100 * (cost_off - cost_cold), cost_off),
                "cache_read_share_of_input": ratio(read, sent),
                "cache_write_tokens_per_question": mean(row.get("cache_write_tokens") for row in on),
                "latency_p50_off_s": percentile((row.get("elapsed_s") for row in off), 50),
                "latency_p50_on_s": percentile((row.get("elapsed_s") for row in on), 50),
                "latency_p95_off_s": percentile((row.get("elapsed_s") for row in off), 95),
                "latency_p95_on_s": percentile((row.get("elapsed_s") for row in on), 95),
                "accuracy_off": share(row.get("passed") for row in off),
                "accuracy_on": share(row.get("passed") for row in on),
            }
        )
    return table


def question_table(cases: list[Row]) -> list[Row]:
    """One row per question and model: how many repeats passed. The grid behind the heat map."""
    table = []
    for (dataset, case, model, caching), runs in group(cases, "dataset", "case", "model", "caching").items():
        table.append(
            {
                "dataset": dataset,
                "case": case,
                "category": runs[0].get("category"),
                "difficulty": runs[0].get("difficulty"),
                "behavior": runs[0].get("behavior"),
                "model": model,
                "caching": caching,
                "repeats": len(runs),
                "passed": sum(1 for run in runs if run.get("passed")),
                "pass_rate": share(run.get("passed") for run in runs),
                "cost_mean_usd": mean(run.get("cost_usd") for run in runs),
                "latency_mean_s": mean(run.get("elapsed_s") for run in runs),
            }
        )
    return table


TABLES: dict[str, tuple[str, Callable]] = {
    "by_model": ("Every measure for each model on each question set", None),  # type: ignore[dict-item]
    "by_category": ("The same measures for each question category", lambda cases, calls: by_field(cases, "category", CATEGORIES)),
    "by_difficulty": ("The same measures for each difficulty", lambda cases, calls: by_field(cases, "difficulty", DIFFICULTIES)),
    "latency": ("Seconds to answer: mean and percentiles", lambda cases, calls: latency(cases)),
    "tokens_and_cost": ("Tokens by kind and what each kind cost", lambda cases, calls: tokens_and_cost(cases)),
    "error_taxonomy": ("Why failed cases failed", lambda cases, calls: error_taxonomy(cases)),
    "refusals": ("What the agent did against what it should have done", lambda cases, calls: refusals(cases)),
    "citations": ("Where the numbers in the findings came from", lambda cases, calls: citation_table(cases)),
    "consistency": ("How far repeats of the same question agree", lambda cases, calls: consistency(cases)),
    "unstable_questions": ("Questions whose repeats did not all end the same way", lambda cases, calls: unstable_questions(cases)),
    "caching": ("Prompt caching off against on", caching_comparison),
    "questions": ("Pass rate of every question on every model", lambda cases, calls: question_table(cases)),
}


# --------------------------------------------------------------------------- writing


def write_csv(path: Path, rows: Sequence[Row], columns: Sequence[str] | None = None) -> None:
    columns = list(columns) if columns is not None else list(dict.fromkeys(name for row in rows for name in row))
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(columns)
        for row in rows:
            writer.writerow([tidy(row.get(name)) for name in columns])


def write_workbook(path: Path, sheets: dict[str, tuple[Sequence[str], Sequence[Row]]]) -> bool:
    """The tables as one workbook, for pasting into Word or PowerPoint. Skipped without openpyxl."""
    try:
        from openpyxl import Workbook
        from openpyxl.styles import Font
    except ImportError:
        return False
    book = Workbook()
    book.remove(book.active)
    for name, (columns, rows) in sheets.items():
        sheet = book.create_sheet(name[:31])
        sheet.append(list(columns))
        for cell in sheet[1]:
            cell.font = Font(bold=True)
        for row in rows:
            sheet.append([tidy(row.get(column)) for column in columns])
        sheet.freeze_panes = "A2"
    book.save(path)
    return True


def _percent(value: float | None) -> str:
    return "n/a" if value is None else f"{100 * value:.1f}%"


def _money(value: float | None, places: int = 2) -> str:
    return "n/a" if value is None else f"${value:,.{places}f}"


def _pct_number(value: float | None) -> str:
    """A percentage already scaled to 100, or "n/a" when it cannot be computed (a $0 model)."""
    return "n/a" if value is None else f"{value:.1f}%"


def _seconds(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.1f} s"


def summary_markdown(
    root: Path,
    cases: list[Row],
    errors: list[Row],
    tables: dict[str, list[Row]],
    *,
    sources: Sequence[Path] = (),
    incomplete: Sequence[Row] = (),
) -> str:
    manifest_path = root / "MANIFEST.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.exists() else {}
    sessions = manifest.get("sessions", [])
    title = f"# Evaluation comparison: {', '.join(source.name for source in sources)}" if sources else f"# Evaluation campaign: {root.name}"
    lines = [
        title,
        "",
        "Built from the saved results by `python -m sql_agent.evaluate_summary`. Every figure here is",
        "computed from `runs/`; nothing is typed in. Column meanings are in `DATA_DICTIONARY.md`.",
        "",
        f"- Cases saved: {len(cases):,}. Attempts not scored because the API was unavailable: {len(errors):,}.",
        f"- Spent: {_money(sum(row.get('cost_usd') or 0 for row in [*cases, *errors]))}.",
    ]
    if sources:
        lines.append(f"- Read from {len(sources)} campaigns: {', '.join(f'`{source}`' for source in sources)}. Each keeps its own raw results and checksums.")
    if incomplete:
        lines.append(f"- Left out because they stopped before every question was asked: {len(incomplete)} run(s).")
        lines += [
            f"  - {row['dataset']} {row['model']} caching {row['caching']} repeat {row['repeat']}: {row['answered']} of {row['questions']} questions"
            for row in incomplete
        ]
    if sessions and not sources:
        commits = sorted({session.get("git", {}).get("commit", "")[:10] for session in sessions} - {""})
        lines.append(f"- Run between {sessions[0].get('started_at')} and {sessions[-1].get('ended_at', 'not finished')}, on commit {', '.join(commits) or 'unknown'}.")
    lines += ["", "## Each model on each question set", ""]
    lines += [
        "| Set | Model | Caching | Repeats | Accuracy | Lowest and highest repeat | Execution accuracy | Cost per question | p50 | p95 |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for row in tables["by_model"]:
        lines.append(
            f"| {row['dataset']} | {row['model']} | {row['caching']} | {row['repeats']} | {_percent(row['accuracy'])} | "
            f"{_percent(row['accuracy_min_repeat'])} to {_percent(row['accuracy_max_repeat'])} | {_percent(row['execution_accuracy'])} | "
            f"{_money(row['cost_per_question_usd'], 4)} | {_seconds(row['latency_p50_s'])} | {_seconds(row['latency_p95_s'])} |"
        )
    if tables["caching"]:
        lines += ["", "## Prompt caching, off against on", ""]
        lines += [
            "| Set | Model | Off | On, warm | On, cold | Saving warm | Saving cold | Cache-read share of input |",
            "|---|---|---|---|---|---|---|---|",
        ]
        for row in tables["caching"]:
            lines.append(
                f"| {row['dataset']} | {row['model']} | {_money(row['cost_per_question_off_usd'], 4)} | "
                f"{_money(row['cost_per_question_on_warm_usd'], 4)} | {_money(row['cost_per_question_on_cold_usd'], 4)} | "
                f"{_pct_number(row['saving_warm_pct'])} | {_pct_number(row['saving_cold_pct'])} | {_percent(row['cache_read_share_of_input'])} |"
            )
    lines += ["", "## Tables", ""]
    lines += ["| File | Holds |", "|---|---|", "| `tables/cases.csv` | One row per question asked, with every measure |", "| `tables/calls.csv` | One row per model call |"]
    lines += [f"| `tables/{name}.csv` | {description} |" for name, (description, _) in TABLES.items()]
    return "\n".join(lines) + "\n"


def data_dictionary(tables: dict[str, list[Row]]) -> str:
    lines = [
        "# Data dictionary",
        "",
        "Every file of an evaluation campaign and every column of its tables.",
        "",
        "## Files",
        "",
        "| Path | Holds |",
        "|---|---|",
        "| `MANIFEST.json` | When each session ran, on which commit, with which arguments and package versions, the price table used, the runs planned and finished, and the total spent |",
        "| `inputs/<dataset>/` | The question file, the frozen gold values and the system prompt exactly as the run used them |",
        "| `runs/<dataset>/<model>/<caching>/rep<k>/run.json` | That run's settings, start and end, and totals |",
        "| `.../results.jsonl` | One line per question, written as each finished. Never edited |",
        "| `.../rescored.jsonl` | The same lines scored again from the traces, when `evaluate --rescore` has been run. Used in place of results.jsonl when present |",
        "| `.../traces/<question>.json` | The whole run of one question: the answer as returned, every step with the model's thinking summaries, every query with its SQL, row count, columns and error, and every model call's tokens. No result rows |",
        "| `.../traces/<question>.json`, for a run that failed | What it did before it failed: its steps and model calls, marked partial |",
        "| `.../errors.jsonl` | Attempts that failed because the API was unavailable. Never scored, and asked again when the campaign is resumed |",
        "| `tables/` | Everything below, rebuilt from `runs/` by `python -m sql_agent.evaluate_summary` |",
        "| `figures/` | Drawn from `tables/` by `evals/make_figures.py`: `report/` at 300 dpi with serif type, `slides/` sized for 16:9, and `data/` with the numbers each figure plots |",
        "| `SHA256SUMS` | Checksums of `MANIFEST.json`, `inputs/` and `runs/`, to show the raw results have not changed |",
        "",
        "Result rows from the datasets are never saved. The SQL, the row counts and the column names are,",
        "so any result can be produced again with `evaluate --rescore`, which calls no model.",
        "",
        "## tables/cases.csv",
        "",
        "| Column | Meaning |",
        "|---|---|",
    ]
    lines += [f"| `{name}` | {meaning} |" for name, meaning in CASE_COLUMNS.items()]
    lines += ["", "## tables/calls.csv", "", "| Column | Meaning |", "|---|---|"]
    lines += [f"| `{name}` | {meaning} |" for name, meaning in CALL_COLUMNS.items()]
    lines += ["", "## Summary tables", ""]
    for name, (description, _) in TABLES.items():
        columns = list(dict.fromkeys(column for row in tables.get(name, []) for column in row))
        lines += [f"### tables/{name}.csv", "", f"{description}.", ""]
        lines += [f"- `{column}`: {MEASURES.get(column, CASE_COLUMNS.get(column, 'see the table description'))}" for column in columns]
        lines.append("")
    return "\n".join(lines)


MEASURES: dict[str, str] = {
    "cases": "Cases in the group, every repeat counted.",
    "repeats": "Repeats of the run that are in the group.",
    "accuracy": "Share of cases whose checks all passed.",
    "accuracy_min_repeat": "The lowest accuracy of any one repeat.",
    "accuracy_max_repeat": "The highest accuracy of any one repeat.",
    "accuracy_sd_repeats": "Sample standard deviation of accuracy across repeats.",
    "execution_accuracy": "Among answerable questions, the share where every gold value was in the agent's own query results.",
    "answerable_accuracy": "Accuracy on the questions a right answer answers.",
    "false_refusal_rate": "Among answerable questions, the share that were declined.",
    "correct_decline_rate": "Among questions that should be clarified, refused or blocked, the share that passed.",
    "traceability_issue_rate": "Share of answers in which our own check found a claim that could not be traced.",
    "citation_correctness": "Supported numbers divided by supported plus miscited ones.",
    "citations_checked": "Supported plus miscited numbers.",
    "numbers_unverifiable_share": "Share of numbers in findings that were in no result.",
    "no_answer_rate": "Share of cases that ended without an answer.",
    "cost_per_question_usd": "Mean cost of a case.",
    "cost_per_correct_usd": "Total cost divided by the number of passed cases.",
    "cost_per_set_usd": "Mean cost of answering the whole set once.",
    "runtime_per_set_s": "Mean wall-clock seconds to run the whole set once, with the run's workers.",
    "answer_time_per_set_s": "Mean of the summed answer times of a set, which is what one worker would take.",
    "latency_mean_s": "Mean seconds to answer.",
    "latency_p50_s": "Median seconds to answer.",
    "latency_p95_s": "95th percentile of seconds to answer.",
    "input_tokens_mean": "Mean input tokens per case.",
    "output_tokens_mean": "Mean output tokens per case.",
    "model_calls_mean": "Mean model calls for the scored question.",
    "tool_calls_mean": "Mean tool calls for the scored question.",
    "steps_mean": "Mean recorded steps for the scored question.",
    "sql_error_rate": "Failed queries divided by all queries.",
    "retry_rate": "Tool calls made straight after a failure, divided by all queries.",
    "first_sql_success_rate": "Share of runs whose first query succeeded.",
    "over_query_budget_rate": "Among questions with a query budget, the share that went over it. Reported, not part of accuracy.",
    "server_cost_per_question_usd": "For a self-hosted model: its server's hourly price times the run's wall-clock time, divided by the questions answered. Empty for API models.",
    "models_served": "Models that served the calls.",
    "served_as_asked": "True when the only model that served was the one asked for.",
}


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def write_checksums(root: Path, target: Path, files: Iterable[Path]) -> None:
    lines = [f"{sha256(path)}  {path.relative_to(root).as_posix()}" for path in sorted(files) if path.is_file()]
    target.write_text("\n".join(lines) + "\n", encoding="utf-8")


def load_runs(root: Path) -> dict[Key, Row]:
    """Each run.json of a campaign, keyed by dataset, model, caching and repeat."""
    runs = {}
    for run_path in (root / "runs").rglob("run.json"):
        run = json.loads(run_path.read_text(encoding="utf-8"))
        runs[(run["dataset"], run["model"], "on" if run["caching"] else "off", run["repeat"])] = run
    return runs


def incomplete_runs(cases: list[Row], errors: list[Row], runs: dict[Key, Row]) -> list[Row]:
    """Runs that stopped before every question was answered or found unavailable.

    Such a run is kept as it is in `runs/` but left out of every table: its accuracy and cost
    would describe a different, easier or harder, set of questions than the others.
    """
    answered = group(cases, "dataset", "model", "caching", "repeat")
    unavailable = group(errors, "dataset", "model", "caching", "repeat")
    short = []
    for key, run in sorted(runs.items(), key=lambda item: tuple(str(part) for part in item[0])):
        done = {row["case"] for row in answered.get(key, [])}
        lost = {row["case"] for row in unavailable.get(key, [])} - done
        planned = run.get("questions") or 0
        if len(done) + len(lost) < planned:
            short.append(
                {"dataset": key[0], "model": key[1], "caching": key[2], "repeat": key[3], "answered": len(done), "questions": planned}
            )
    return short


def build(root: Path, also: Sequence[Path] = (), out: Path | None = None) -> dict[str, list[Row]]:
    """Write every table of a campaign, or of several campaigns read together, and return them.

    With `also`, the runs of the other campaigns are read beside this one's, which is how a
    new campaign is compared with an archived one without writing anything into the archive.
    `out` is where tables, SUMMARY.md and DATA_DICTIONARY.md go; by default the campaign itself.
    """
    sources = [root, *also]
    out_root = out or root
    cases, calls, errors, runs = [], [], [], {}
    held_by: dict[Key, Path] = {}
    for source in sources:
        more_runs = load_runs(source)
        for run_key in more_runs:
            if run_key in held_by:
                raise SystemExit(
                    f"{held_by[run_key]} and {source} both hold the run {' '.join(str(part) for part in run_key)}; "
                    "read together, their answers would be mixed."
                )
            held_by[run_key] = source
        more_cases, more_calls, more_errors = load_campaign(source)
        cases += more_cases
        calls += more_calls
        errors += more_errors
        runs.update(more_runs)
    short = incomplete_runs(cases, errors, runs)
    left_out = {(row["dataset"], row["model"], row["caching"], row["repeat"]) for row in short}
    if left_out:
        key = lambda row: (row["dataset"], row["model"], row["caching"], row["repeat"])  # noqa: E731
        cases = [row for row in cases if key(row) not in left_out]
        calls = [row for row in calls if key(row) not in left_out]
        errors = [row for row in errors if key(row) not in left_out]
    if not cases:
        raise SystemExit(f"No complete saved results under {', '.join(str(source / 'runs') for source in sources)}.")

    tables: dict[str, list[Row]] = {"by_model": by_model(cases, runs)}
    for name, (_, builder) in TABLES.items():
        if builder is not None:
            tables[name] = builder(cases, calls)

    out_dir = out_root / "tables"
    out_dir.mkdir(parents=True, exist_ok=True)
    write_csv(out_dir / "cases.csv", cases, list(CASE_COLUMNS))
    write_csv(out_dir / "calls.csv", calls, list(CALL_COLUMNS))
    sheets: dict[str, tuple[Sequence[str], Sequence[Row]]] = {}
    for name, rows in tables.items():
        columns = list(dict.fromkeys(column for row in rows for column in row))
        write_csv(out_dir / f"{name}.csv", rows, columns)
        sheets[name] = (columns, rows)
    sheets["cases"] = (list(CASE_COLUMNS), cases)
    write_workbook(out_dir / "tables.xlsx", sheets)
    summary = summary_markdown(root, cases, errors, tables, sources=sources if also else (), incomplete=short)
    (out_root / "SUMMARY.md").write_text(summary, encoding="utf-8")
    (out_root / "DATA_DICTIONARY.md").write_text(data_dictionary(tables), encoding="utf-8")

    if out_root == root and not also:
        # The raw results' checksums belong to the campaign that holds them.
        raw = [root / "MANIFEST.json", *(root / "inputs").rglob("*"), *(root / "runs").rglob("*")]
        write_checksums(root, root / "SHA256SUMS", raw)
    # The workbook is left out: a spreadsheet file carries the time it was written.
    write_checksums(out_root, out_dir / "SHA256SUMS", [path for path in out_dir.glob("*.csv")])
    return tables


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m sql_agent.evaluate_summary",
        description="Build the tables of an evaluation campaign from its saved results. No model calls.",
    )
    parser.add_argument("campaign", type=Path, help="the campaign folder")
    parser.add_argument(
        "--also", type=Path, action="append", default=[], help="another campaign to read beside it, never written to"
    )
    parser.add_argument("--out", type=Path, help="where the tables go; by default the campaign folder")
    args = parser.parse_args(sys.argv[1:] if argv is None else argv)
    if args.also and args.out is None:
        parser.error("--also needs --out, so nothing is written into a campaign that is only read")
    out = args.out or args.campaign
    tables = build(args.campaign, args.also, args.out)
    print(f"Wrote {len(tables) + 2} tables to {out / 'tables'}, with SUMMARY.md and DATA_DICTIONARY.md")
    for row in tables["by_model"]:
        print(
            f"  {row['dataset']:<8} {row['model']:<20} caching {row['caching']:<3} "
            f"{_percent(row['accuracy']):>6} over {row['repeats']} repeat(s), {_money(row['cost_per_question_usd'], 4)} per question"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
