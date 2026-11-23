"""The agent: a question in plain language becomes an explained answer.

This module is the reusable core. The command line in main.py is a thin wrapper around it,
and a web service can call the same `answer` method later without changes.
"""

from __future__ import annotations

import re
import time
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from typing import Callable

import anthropic
from langchain.agents import create_agent
from langchain.agents.structured_output import ProviderStrategy
from langgraph.errors import GraphRecursionError

from .answer import AnswerIssues, Draft, StructuredAnswer, check_answer, draft_from_partial, render_answer
from .charts import Chart, resolve_charts
from .config import Settings, load_settings
from .datasets import Dataset, get_dataset
from .db import ReadOnlyDatabase
from .llm import build_chat_model
from .prompts import build_system_prompt
from .semantic import SemanticLayer, load_dataset_layer, resolve_as_of_date
from .tools import QueryRecord, ToolBox

# How many model and tool turns one question may take before it is stopped.
DEFAULT_MAX_STEPS = 30

# How many earlier questions a follow-up sees. Older ones are dropped to bound the cost.
MAX_HISTORY_TURNS = 6

# An earlier answer is context, not evidence, so its query citations are removed: query
# numbers restart with every question and must only ever point at this question's SQL.
CITATION_PATTERN = re.compile(r" ?\[(?:query [\d, ]+|no query cited)\]")


class AgentError(RuntimeError):
    """The agent could not produce an answer."""


class AgentStopped(AgentError):
    """The person stopped the question before the answer was finished."""


def describe_failure(exc: BaseException) -> tuple[str, str] | None:
    """A kind and a message for a failure worth explaining, or None for anything else.

    The command line and the HTTP service both use this, so a failure reads the same in
    each. The kinds are agent, auth, api and connection.
    """
    if isinstance(exc, AgentStopped):
        return "stopped", str(exc)
    if isinstance(exc, AgentError):
        return "agent", str(exc)
    if isinstance(exc, anthropic.AuthenticationError):
        return "auth", "The API key was rejected. Check ANTHROPIC_API_KEY in Backend/.env."
    if isinstance(exc, anthropic.APIStatusError):
        return "api", f"The Anthropic API returned an error: {exc.message}"
    if isinstance(exc, anthropic.APIConnectionError):
        return "connection", "Could not reach the Anthropic API. Check the network connection."
    return None


@dataclass(frozen=True)
class Turn:
    """An earlier question in the same conversation, as the agent is shown it again."""

    question: str
    answer: str
    """The rendered answer, with its query citations removed."""
    sql: tuple[str, ...] = ()
    """The SQL that succeeded, so a follow-up can adapt it instead of starting over."""

    def as_messages(self) -> list[dict]:
        reply = self.answer
        if self.sql:
            reply += "\n\nSQL that produced this earlier answer:\n\n" + "\n\n".join(self.sql)
        return [{"role": "user", "content": self.question}, {"role": "assistant", "content": reply}]


@dataclass(frozen=True)
class AgentResult:
    question: str
    answer: str
    """The rendered answer. The exact parts come from our own records, not from prose."""
    structured: StructuredAnswer | None
    issues: AnswerIssues
    queries: tuple[QueryRecord, ...]
    as_of: date
    model: str
    elapsed_s: float
    input_tokens: int
    output_tokens: int
    history: tuple[Turn, ...] = ()
    """The earlier turns the agent was shown, oldest first."""
    charts: tuple[Chart, ...] = ()
    """The charts asked for that could be drawn, with values read from the run."""
    effort: str | None = None
    """The effort the model ran at."""
    dataset: str = "synthea"
    """The dataset the question was answered from."""

    @property
    def successful_queries(self) -> tuple[QueryRecord, ...]:
        return tuple(record for record in self.queries if record.ok)

    def as_turn(self) -> Turn:
        """This run, in the form a follow-up question sees it."""
        return Turn(
            question=self.question,
            answer=CITATION_PATTERN.sub("", self.answer),
            sql=tuple(record.sql for record in self.successful_queries),
        )


class SqlAgent:
    def __init__(
        self,
        settings: Settings | None = None,
        *,
        dataset: Dataset | None = None,
        db: ReadOnlyDatabase | None = None,
        layer: SemanticLayer | None = None,
        max_steps: int = DEFAULT_MAX_STEPS,
    ) -> None:
        """Answer questions about one dataset: `dataset`, or the settings' if it is left out."""
        self.settings = settings or load_settings()
        self.dataset = dataset or get_dataset(self.settings.dataset)
        self.db = db or ReadOnlyDatabase.for_dataset(self.dataset, self.settings)
        self.layer = layer or load_dataset_layer(self.dataset)
        self.as_of = resolve_as_of_date(self.settings, self.db, self.dataset)
        self.max_steps = max_steps
        self.system_prompt = build_system_prompt(
            self.layer, self.as_of, max_rows=self.db.max_rows, guidance=self.dataset.guidance()
        )

    def answer(
        self,
        question: str,
        *,
        history: Sequence[Turn] = (),
        on_event: Callable[[str, str], None] | None = None,
        on_draft: Callable[[Draft], None] | None = None,
        model: str | None = None,
        effort: str | None = None,
        should_stop: Callable[[], bool] | None = None,
    ) -> AgentResult:
        """Answer one question, recording every query that ran along the way.

        `history` holds the earlier turns of a conversation, so a follow-up such as "what
        about heart disease?" can be understood. Only the most recent turns are kept.
        `on_draft` is called with the answer's text as the model writes it, before it has
        been checked. The returned result is the only checked answer.

        `model` and `effort` choose the model for this question; left out, the settings'
        defaults are used. Callers check them against the catalog first.

        `should_stop` is asked at every step and every piece of streamed text. Once it says
        yes, the run ends with AgentStopped, which closes the model's stream, so nothing more
        is generated or paid for.
        """
        question = (question or "").strip()
        if not question:
            raise AgentError("Ask a question.")
        history = tuple(history)[-MAX_HISTORY_TURNS:]
        messages = [message for turn in history for message in turn.as_messages()]
        messages.append({"role": "user", "content": question})

        toolbox = ToolBox(db=self.db, layer=self.layer, as_of=self.as_of, on_event=on_event)
        model = model or self.settings.model
        effort = effort or self.settings.effort
        agent = create_agent(
            build_chat_model(self.settings, model=model, effort=effort),
            toolbox.tools(),
            system_prompt=self.system_prompt,
            # Always the API's native structured output, never a tool call standing in for
            # it: the draft is read from the answer's JSON as it streams, and LangChain would
            # otherwise fall back to a tool for models it has no profile for.
            response_format=ProviderStrategy(StructuredAnswer),
        )

        started = time.perf_counter()
        drafts = _DraftReader(on_draft)
        state: dict = {}
        try:
            # The model's output is streamed so the answer can be shown while it is
            # written. "values" carries the state after each step, and the last is final.
            for mode, payload in agent.stream(
                {"messages": messages},
                config={"recursion_limit": self.max_steps},
                stream_mode=["messages", "values"],
            ):
                if should_stop is not None and should_stop():
                    raise AgentStopped("Stopped before the answer was finished. Nothing was saved for this question.")
                if mode == "values":
                    state = payload
                else:
                    drafts.read(payload[0])
        except GraphRecursionError:
            raise AgentError(
                f"The agent was still working after {self.max_steps} steps and was stopped. "
                "Try asking a narrower question."
            ) from None

        messages = state.get("messages", [])
        queries = tuple(toolbox.queries)
        structured = state.get("structured_response")
        if isinstance(structured, StructuredAnswer):
            issues = check_answer(structured, queries, self.layer, as_of=self.as_of)
            answer_text = render_answer(structured, queries, self.layer, as_of=self.as_of)
            charts, _ = resolve_charts(structured.charts, queries)
        else:
            # The model answered in prose instead of filling in the schema. Rare, but the
            # answer is still worth returning rather than failing the whole run.
            structured, issues, charts = None, AnswerIssues(), ()
            answer_text = _final_text(messages)
        if not answer_text:
            raise AgentError("The model finished without writing an answer.")

        input_tokens, output_tokens = _token_totals(messages)
        return AgentResult(
            question=question,
            answer=answer_text,
            structured=structured,
            issues=issues,
            queries=queries,
            as_of=self.as_of,
            model=model,
            effort=effort,
            elapsed_s=time.perf_counter() - started,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            history=history,
            charts=charts,
            dataset=self.dataset.id,
        )


class _DraftReader:
    """Follows the model's output as it streams, reporting the answer written so far.

    The structured answer arrives as JSON text in pieces. Text the model writes in any
    other message, such as a remark before a tool call, is not an answer and is ignored.
    """

    def __init__(self, on_draft: Callable[[Draft], None] | None) -> None:
        self.on_draft = on_draft
        self._message_id: str | None = None
        self._text = ""
        self._last: Draft | None = None

    def read(self, chunk: object) -> None:
        if self.on_draft is None or getattr(chunk, "type", None) != "AIMessageChunk":
            return
        text = getattr(chunk, "text", "") or ""
        if getattr(chunk, "id", None) != self._message_id:
            self._message_id, self._text = getattr(chunk, "id", None), ""
        if not text:
            return
        self._text += text
        draft = draft_from_partial(self._text)
        if draft is not None and draft != self._last:
            self._last = draft
            self.on_draft(draft)


def _final_text(messages: list) -> str:
    for message in reversed(messages):
        if getattr(message, "type", None) == "ai":
            text = (getattr(message, "text", "") or "").strip()
            if text:
                return text
    return ""


def _token_totals(messages: list) -> tuple[int, int]:
    input_tokens = output_tokens = 0
    for message in messages:
        usage = getattr(message, "usage_metadata", None)
        if usage:
            input_tokens += usage.get("input_tokens", 0)
            output_tokens += usage.get("output_tokens", 0)
    return input_tokens, output_tokens
