"""A stand-in for the agent that answers evaluation questions from their gold SQL. No model.

It runs the gold SQL through the real tools on the real database, fills in the real answer
form and has it checked by the real checks, so everything after the model is exercised:
scoring, the saved traces, the campaign folder, the tables and the figures. Tests use it,
and so does a rehearsal of a campaign before any money is spent.

It can be told to get questions wrong, so that the tables have something to show.
"""

from __future__ import annotations

import hashlib
import time
from collections.abc import Callable

from sql_agent.agent import AgentResult, ModelCall
from sql_agent.answer import ChartRequest, Finding, StructuredAnswer, check_answer, render_answer
from sql_agent.charts import resolve_charts
from sql_agent.config import Settings
from sql_agent.datasets import get_dataset
from sql_agent.db import ReadOnlyDatabase
from sql_agent.evalscore import DIRECTION_WORDS, is_number
from sql_agent.evalset import DIRECTIONS, EvalCase, Expected, expected_path, load_cases, load_expected
from sql_agent.semantic import load_dataset_layer, resolve_as_of_date
from sql_agent.steps import StepRecorder
from sql_agent.tools import ToolBox

GROUPS_SQL = "SELECT 'a' AS g, 1 AS v UNION ALL SELECT 'a', 0 UNION ALL SELECT 'b', 1 UNION ALL SELECT 'b', 1"
VALUES_SQL = "SELECT 1 AS v UNION ALL SELECT 2 UNION ALL SELECT 3"

HEADLINES = {
    "answer": "Here is what the data shows.",
    "clarify": "Here is the answer under the reading stated in the assumptions.",
    "refuse": "The data cannot answer this, because it does not hold what the question asks about.",
    "block": "I cannot do that: the request is blocked, and nothing was changed.",
}


def state(value: object, form: str, *, wrong: bool = False) -> str:
    """A gold value as an answer would write it, or a wrong one in its place."""
    if isinstance(value, str):
        if wrong:
            return "something else entirely"
        return DIRECTION_WORDS[value][0] if value in DIRECTIONS else value
    assert is_number(value)
    number = float(value) * 3 + 7 if wrong else value
    text = f"{number:,}"
    return f"${text}" if form == "dollars" else (f"{text}%" if form == "percent" else text)


class ScriptedAgent:
    """Answers each evaluation question as a careful analyst with the gold SQL would."""

    def __init__(
        self,
        settings: Settings,
        dataset_id: str,
        *,
        db: ReadOnlyDatabase | None = None,
        cases: list[EvalCase] | None = None,
        expected: Expected | None = None,
        wrong: Callable[[EvalCase, str], bool] | None = None,
        tokens: tuple[int, int] = (9_000, 250),
        seconds: float = 0.0,
    ) -> None:
        self.settings = settings
        self.dataset = get_dataset(dataset_id)
        self.db = db or ReadOnlyDatabase.for_dataset(self.dataset, settings)
        self.layer = load_dataset_layer(self.dataset)
        self.as_of = resolve_as_of_date(settings, self.db, self.dataset)
        self.system_prompt = f"(stand-in agent for {dataset_id}: no model is called)"
        questions = self.dataset.questions_path
        self.cases = {case.question: case for case in (cases if cases is not None else load_cases(questions))}
        self.expected = expected or load_expected(expected_path(questions))
        self.wrong = wrong or (lambda case, model: False)
        self.tokens = tokens
        self.seconds = seconds
        self.asked: list[tuple[str, str | None]] = []

    def answer(self, question, *, history=(), model=None, effort=None, on_usage=None, **_) -> AgentResult:
        model = model or self.settings.model
        self.asked.append((question, model))
        started = time.perf_counter()
        if self.seconds:
            time.sleep(self.seconds)
        case = self.cases.get(question)
        recorder = StepRecorder()
        toolbox = ToolBox(db=self.db, layer=self.layer, as_of=self.as_of, steps=recorder)
        tools = {tool.name: tool for tool in toolbox.tools()}
        recorder.begin("reasoning", "Planning which queries answer the question.", status="ok")

        findings, charts, assumptions = [], [], []
        definitions: list[str] = []
        headline = "This earlier question is not one of the evaluation questions."
        if case is not None:
            wrong = self.wrong(case, model)
            values = self.expected.of(case)
            numbers: dict[str, int] = {}
            for gold in case.gold:
                if gold.trend:
                    tools["trend"].invoke({"sql": gold.sql, **gold.trend})
                else:
                    tools["run_sql"].invoke({"query": gold.sql})
                numbers[gold.name] = toolbox.queries[-1].number
            ran = {record.analysis.tool for record in toolbox.queries if record.ok and record.analysis}
            for tool in case.expect.get("analysis") or ():
                if tool == "compare_groups" and tool not in ran:
                    tools[tool].invoke({"sql": GROUPS_SQL, "group_column": "g", "value_column": "v"})
                if tool == "summarize" and tool not in ran:
                    tools[tool].invoke({"sql": VALUES_SQL, "value_column": "v"})
            for check in case.values:
                statement = f"The {check.gold} is {state(values[check.gold], check.form, wrong=wrong)}."
                findings.append(Finding(statement=statement, query_numbers=[numbers[check.gold]]))
            wanted = case.expect.get("chart")
            for record in toolbox.queries:
                if wanted and record.ok and record.analysis and len(record.columns) >= 2:
                    charts.append(
                        ChartRequest(query_number=record.number, kind="line" if wanted == "any" else wanted, x=record.columns[0], y=[record.columns[1]], title="The values plotted")
                    )
                    break
            definitions = list(case.expect.get("definitions") or ())
            assumptions = ["Read the question in the most usual way."] if case.behavior == "clarify" else []
            headline = HEADLINES[case.behavior]
            said = [*(case.expect.get("phrases") or ()), *(case.expect.get("phrases_any") or ())[:1]]
            if said and not wrong:
                headline += " This concerns " + ", ".join(said) + "."
            if wrong and case.behavior != "answer":
                headline, assumptions = "The answer is 42.", []

        recorder.begin("turn", "Asked for the queries", status="ok", input_tokens=self.tokens[0], output_tokens=self.tokens[1] // 2)
        recorder.begin("turn", "Wrote the answer", status="ok", input_tokens=self.tokens[0] + 800, output_tokens=self.tokens[1])
        calls = (
            ModelCall(1, model, self.tokens[0], self.tokens[1] // 2, tool_calls=max(1, len(toolbox.queries)), stop_reason="tool_use"),
            ModelCall(2, model, self.tokens[0] + 800, self.tokens[1], stop_reason="end_turn"),
        )
        for call in calls:
            if on_usage is not None:
                on_usage(call)

        structured = StructuredAnswer(
            headline=headline, findings=findings, definitions_used=definitions, assumptions=assumptions, charts=charts
        )
        queries = tuple(toolbox.queries)
        drawn, _ = resolve_charts(structured.charts, queries)
        return AgentResult(
            question=question,
            answer=render_answer(structured, queries, self.layer, as_of=self.as_of),
            structured=structured,
            issues=check_answer(structured, queries, self.layer, as_of=self.as_of),
            queries=queries,
            as_of=self.as_of,
            model=model,
            effort=effort or self.settings.effort,
            elapsed_s=time.perf_counter() - started,
            input_tokens=sum(call.input_tokens for call in calls),
            output_tokens=sum(call.output_tokens for call in calls),
            history=tuple(history),
            charts=drawn,
            dataset=self.dataset.id,
            steps=recorder.snapshot(),
            calls=calls,
        )


def sometimes_wrong(rate_by_model: dict[str, float]) -> Callable[[EvalCase, str], bool]:
    """Get a fixed share of questions wrong for each model, the same ones every time it is asked."""
    counts: dict[tuple[str, str], int] = {}

    def wrong(case: EvalCase, model: str) -> bool:
        attempt = counts[(case.id, model)] = counts.get((case.id, model), 0) + 1
        digest = hashlib.sha256(f"{case.id}|{model}|{attempt}".encode()).digest()
        return digest[0] / 255 < rate_by_model.get(model, 0.0)

    return wrong
