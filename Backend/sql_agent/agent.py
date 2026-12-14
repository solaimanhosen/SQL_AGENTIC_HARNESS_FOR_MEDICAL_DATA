"""The agent: a question in plain language becomes an explained answer.

This module is the reusable core. The command line in main.py is a thin wrapper around it,
and a web service can call the same `answer` method later without changes.
"""

from __future__ import annotations

import importlib
import re
import time
import warnings
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from typing import Callable

import anthropic
from langchain.agents import create_agent
from langchain.agents.structured_output import ProviderStrategy, StructuredOutputError, ToolStrategy
from langchain_anthropic.middleware import AnthropicPromptCachingMiddleware
from langgraph.errors import GraphRecursionError

from .answer import AnswerIssues, Draft, StructuredAnswer, check_answer, draft_from_partial, render_answer
from .charts import Chart, resolve_charts
from .config import Settings, load_settings
from .datasets import Dataset, get_dataset
from .db import ReadOnlyDatabase
from .llm import build_chat_model
from .models import find_model
from .prompts import build_system_prompt
from .semantic import SemanticLayer, load_dataset_layer, resolve_as_of_date
from .steps import StepRecorder, clip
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


class AgentOverLimit(AgentError):
    """The run was ended between model calls because the person's usage limit was reached."""


def _transport_errors() -> tuple[type[BaseException], ...]:
    """The HTTP libraries' own errors for a connection that failed or dropped part-way.

    The Anthropic client wraps failures to connect, but an error while a streamed reply is
    being read reaches us unwrapped, from httpx2 (the client's HTTP library) or httpcore2.
    A long answer from a self-hosted model through an SSH tunnel is where that happens.
    """
    found: list[type[BaseException]] = []
    for module_name, names in (
        ("httpx", ("TransportError",)),
        ("httpx2", ("TransportError",)),
        ("httpcore", ("NetworkError", "TimeoutException", "ProtocolError")),
        ("httpcore2", ("NetworkError", "TimeoutException", "ProtocolError")),
    ):
        try:
            module = importlib.import_module(module_name)
        except ImportError:
            continue
        found.extend(getattr(module, name) for name in names if hasattr(module, name))
    return tuple(found)


TRANSPORT_ERRORS = _transport_errors()
UNREACHABLE_MESSAGE = (
    "Could not reach the model's server (the Anthropic API, or our own server for a self-hosted "
    "model). Check the network connection and try again."
)


def describe_failure(exc: BaseException) -> tuple[str, str] | None:
    """A kind and a message for a failure worth explaining, or None for anything else.

    The command line and the HTTP service both use this, so a failure reads the same in
    each. The kinds are agent, stopped, user_budget, auth, api and connection.
    """
    if isinstance(exc, AgentStopped):
        return "stopped", str(exc)
    if isinstance(exc, AgentOverLimit):
        return "user_budget", str(exc)
    if isinstance(exc, AgentError):
        return "agent", str(exc)
    if isinstance(exc, anthropic.AuthenticationError):
        return "auth", "The API key was rejected. Check ANTHROPIC_API_KEY in Backend/.env."
    if isinstance(exc, anthropic.APIStatusError):
        return "api", f"The Anthropic API returned an error: {exc.message}"
    if isinstance(exc, anthropic.APIConnectionError) or isinstance(exc, TRANSPORT_ERRORS):
        return "connection", UNREACHABLE_MESSAGE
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
class ModelCall:
    """One finished call to the model, as the API reported it."""

    index: int
    """1 for the question's first call, counting up."""
    model: str
    """The model that served it, which the refusal fallback can make differ from the one asked for."""
    input_tokens: int
    """Every input token, those read from or written to the prompt cache included."""
    output_tokens: int
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    tool_calls: int = 0
    stop_reason: str | None = None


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
    steps: tuple[dict, ...] = ()
    """What the agent did, in order: model calls, thinking summaries and tool calls (steps.py)."""
    calls: tuple[ModelCall, ...] = ()
    """Each model call with its own tokens. Their totals are input_tokens and output_tokens."""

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
        on_step: Callable[[dict], None] | None = None,
        on_usage: Callable[[ModelCall], None] | None = None,
        over_limit: Callable[[], str | None] | None = None,
        max_tokens: int | None = None,
    ) -> AgentResult:
        """Answer one question, recording every query that ran along the way.

        `on_step` is called with each step as it starts and whenever it changes: a model
        call, a summary of the model's thinking, or a tool call with its input and result
        (steps.py). `on_event` is the older, shorter form of the same news, a kind and one
        line of text, which the command line prints.

        `history` holds the earlier turns of a conversation, so a follow-up such as "what
        about heart disease?" can be understood. Only the most recent turns are kept.
        `on_draft` is called with the answer's text as the model writes it, before it has
        been checked. The returned result is the only checked answer.

        `model` and `effort` choose the model for this question; left out, the settings'
        defaults are used. Callers check them against the catalog first.

        `should_stop` is asked at every step and every piece of streamed text. Once it says
        yes, the run ends with AgentStopped, which closes the model's stream, so nothing more
        is generated or paid for.

        `on_usage` is called with each model call as it finishes, whatever becomes of the
        run, so what a question spent is known even if it fails or is stopped.

        `over_limit` is asked after each model call that wants tools run. If it returns a
        message, the run ends there with AgentOverLimit and that message, before those
        tools or another call. A call that wrote the answer is never thrown away for it.

        `max_tokens` lowers the output limit of each model call for this question.
        """
        question = (question or "").strip()
        if not question:
            raise AgentError("Ask a question.")
        history = tuple(history)[-MAX_HISTORY_TURNS:]
        messages = [message for turn in history for message in turn.as_messages()]
        messages.append({"role": "user", "content": question})

        recorder = StepRecorder(on_step)
        toolbox = ToolBox(db=self.db, layer=self.layer, as_of=self.as_of, on_event=on_event, steps=recorder)
        model = model or self.settings.model
        effort = effort or self.settings.effort
        option = find_model(model)
        self_hosted = option is not None and option.self_hosted
        agent = create_agent(
            build_chat_model(self.settings, model=model, effort=effort, max_tokens=max_tokens),
            toolbox.tools(),
            system_prompt=self.system_prompt + (LOCAL_ANSWER_RULE if self_hosted else ""),
            # Claude: always the API's native structured output, never a tool call standing
            # in for it: the draft is read from the answer's JSON as it streams, and LangChain
            # would otherwise fall back to a tool for models it has no profile for.
            # Self-hosted: the server has no native structured output, so the answer is handed
            # in through a tool, and arrives whole rather than as a streamed draft.
            response_format=ToolStrategy(StructuredAnswer, handle_errors=_AnswerRetries())
            if self_hosted
            else ProviderStrategy(StructuredAnswer),
            # With caching on, the tools, the instructions and the messages so far are marked
            # for the API's five-minute prompt cache, so each later model call of a question
            # pays the cache-read price for what the one before it already sent. A
            # self-hosted server does not take cache markers; it keeps its own cache.
            middleware=[AnthropicPromptCachingMiddleware(ttl="5m")]
            if self.settings.prompt_caching and not self_hosted
            else [],
        )

        started = time.perf_counter()
        drafts = _DraftReader(on_draft)
        reasoning = _ReasoningReader(recorder)
        turns = _TurnReader(
            recorder,
            requested_model=model,
            on_usage=on_usage,
            over_limit=over_limit,
            # A self-hosted model is asked for by its alias on the server, which is its id
            # here, and no fallback exists there: the model that served is the one asked for.
            served_is_requested=self_hosted,
        )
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
                    # A model call has just ended, and its tools have not started yet.
                    reasoning.finish()
                    turns.read(payload.get("messages", []))
                else:
                    drafts.read(payload[0])
                    reasoning.read(payload[0])
        except GraphRecursionError:
            raise AgentError(
                f"The agent was still working after {self.max_steps} steps and was stopped. "
                "Try asking a narrower question."
            ) from None
        except _AnswerRetriesExhausted:
            raise AgentError(NO_VALID_ANSWER_MESSAGE) from None
        except StructuredOutputError:
            # The answer did not arrive as the form asks for it, which is what a reply cut
            # off at the output limit looks like from here.
            raise AgentError(CUT_OFF_MESSAGE) from None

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
            steps=recorder.snapshot(),
            calls=tuple(turns.calls),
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


# How often a thinking summary is reported while it is still being written, in characters.
REASONING_REPORT_EVERY = 160

CUT_OFF_MESSAGE = (
    "The model's reply was cut off at its output limit before it finished, so there is no answer. "
    "Try asking a narrower question."
)

# A self-hosted model's server has no native structured output, so it hands the answer in by
# calling a tool named after the schema (LangChain's ToolStrategy).
ANSWER_TOOL = StructuredAnswer.__name__
# How many times such a model may be told its answer did not fit the form before the run ends.
ANSWER_RETRIES = 2
NO_VALID_ANSWER_MESSAGE = "The model did not hand in a valid answer. Try asking again, or pick another model."
LOCAL_ANSWER_RULE = (
    f"\n\n# Handing in the answer\n\nFinish by calling the {ANSWER_TOOL} tool once, after your last "
    "query and in a message of its own. Never write the answer as plain text."
)
# The answer tool is not forced for these models (their server ignores tool_choice, and
# LangChain drops it whenever thinking is on), so its warning about that says nothing new.
warnings.filterwarnings("ignore", message="tool_choice is forced but thinking is enabled")


class _AnswerRetriesExhausted(Exception):
    """A self-hosted model kept handing in an answer that does not fit the form."""


class _AnswerRetries:
    """ToolStrategy's error handler: tells the model what was wrong, a limited number of times.

    LangChain itself would retry without limit, and a model that keeps getting the form wrong
    would then run until the step limit.
    """

    def __init__(self, limit: int = ANSWER_RETRIES) -> None:
        self.limit = limit
        self.used = 0

    def __call__(self, error: Exception) -> str:
        self.used += 1
        if self.used > self.limit:
            raise _AnswerRetriesExhausted(str(error))
        return f"Error: {error}\n Please fix your mistakes and call {ANSWER_TOOL} again."

# What the model asked for in one turn, as it is told to the reader: singular, plural.
TOOL_NOUNS = {
    "run_sql": ("query", "queries"),
    "summarize": ("analysis", "analyses"),
    "trend": ("analysis", "analyses"),
    "compare_groups": ("analysis", "analyses"),
    "describe_table": ("table description", "table descriptions"),
    "lookup_definition": ("definition", "definitions"),
}


class _ReasoningReader:
    """Follows the summaries of the model's thinking as they stream, one step per summary.

    The API sends a summary, never the thinking itself (llm.py asks for it). It is the
    model's own account of what it is doing, so it is shown as that and checked against
    nothing. Text is reported as it grows, and once more when the model call ends.
    """

    def __init__(self, recorder: StepRecorder) -> None:
        self.recorder = recorder
        self._open: dict[tuple, dict] = {}

    def read(self, chunk: object) -> None:
        if getattr(chunk, "type", None) != "AIMessageChunk":
            return
        content = getattr(chunk, "content", None)
        if not isinstance(content, list):
            return
        for block in content:
            if isinstance(block, dict) and block.get("type") == "thinking" and block.get("thinking"):
                self._add((getattr(chunk, "id", None), block.get("index", 0)), block["thinking"])

    def _add(self, key: tuple, text: str) -> None:
        text = text[: self.recorder.allow_text(len(text))]
        if not text:
            return
        entry = self._open.get(key)
        if entry is None:
            entry = self._open[key] = {"text": "", "reported": 0, "id": None}
        entry["text"] = clip(entry["text"] + text)
        if entry["id"] is None:
            entry["id"] = self.recorder.begin("reasoning", entry["text"], status="running")
            entry["reported"] = len(entry["text"])
        elif len(entry["text"]) - entry["reported"] >= REASONING_REPORT_EVERY:
            self.recorder.update(entry["id"], detail=entry["text"])
            entry["reported"] = len(entry["text"])

    def finish(self) -> None:
        """The model call has ended, so every summary it was writing is complete."""
        for entry in self._open.values():
            self.recorder.update(entry["id"], detail=entry["text"].strip(), status="ok")
        self._open.clear()


class _TurnReader:
    """Reports each finished model call: what it said beside its tool calls, and what it asked for.

    It reads the state after every step. The first state is what the agent was given, the
    question and any earlier turns, and none of that is this run's doing.
    """

    def __init__(
        self,
        recorder: StepRecorder,
        *,
        requested_model: str = "",
        on_usage: Callable[[ModelCall], None] | None = None,
        over_limit: Callable[[], str | None] | None = None,
        served_is_requested: bool = False,
    ) -> None:
        self.recorder = recorder
        self.requested_model = requested_model
        self.served_is_requested = served_is_requested
        self.on_usage = on_usage
        self.over_limit = over_limit
        self.calls: list[ModelCall] = []
        self._seen: int | None = None

    def read(self, messages: list) -> None:
        if self._seen is None:
            self._seen = len(messages)
            return
        fresh, self._seen = messages[self._seen :], max(self._seen, len(messages))
        for message in fresh:
            if getattr(message, "type", None) == "ai":
                self._report(message)

    def _report(self, message: object) -> None:
        calls = getattr(message, "tool_calls", None) or []
        metadata = getattr(message, "response_metadata", None) or {}
        stop_reason = metadata.get("stop_reason")
        usage = getattr(message, "usage_metadata", None) or {}
        if usage:
            # Reported first: the call is paid for whatever is made of its reply below.
            details = usage.get("input_token_details") or {}
            call = ModelCall(
                index=len(self.calls) + 1,
                model=(self.requested_model if self.served_is_requested else None)
                or metadata.get("model_name")
                or self.requested_model,
                input_tokens=usage.get("input_tokens", 0),
                output_tokens=usage.get("output_tokens", 0),
                cache_read_tokens=details.get("cache_read") or 0,
                cache_write_tokens=(details.get("cache_creation") or 0)
                + (details.get("ephemeral_5m_input_tokens") or 0)
                + (details.get("ephemeral_1h_input_tokens") or 0),
                tool_calls=len(calls),
                stop_reason=stop_reason,
            )
            self.calls.append(call)
            if self.on_usage is not None:
                self.on_usage(call)
        if stop_reason == "max_tokens":
            # Its tool calls have not run, and must not: a call cut off part-way can still
            # read as a complete one, with half a statement in it.
            raise AgentError(CUT_OFF_MESSAGE)
        if stop_reason == "refusal":
            raise AgentError("The model declined to answer this question.")

        text = (getattr(message, "text", "") or "").strip()
        if calls and text and not text.startswith("{"):
            text = text[: self.recorder.allow_text(len(text))]
            if text:
                self.recorder.begin("note", clip(text), status="ok")

        self.recorder.begin(
            "turn",
            _describe_turn(calls),
            status="ok",
            input_tokens=usage.get("input_tokens"),
            output_tokens=usage.get("output_tokens"),
        )
        if _asks_for_work(calls) and self.over_limit is not None:
            # More work was asked for. Its tools have not run, and the next call would cost more.
            reason = self.over_limit()
            if reason:
                raise AgentOverLimit(reason)


def _tool_name(call: object) -> str:
    return call.get("name", "") if isinstance(call, dict) else getattr(call, "name", "")


def _asks_for_work(calls: list) -> bool:
    """Whether a model call asked for a tool to run, rather than only handing in its answer."""
    return any(_tool_name(call) != ANSWER_TOOL for call in calls)


def _describe_turn(calls: list) -> str:
    """What one model call asked for, such as "Asked for 2 queries and 1 definition"."""
    if not _asks_for_work(calls):
        return "Wrote the answer"
    calls = [call for call in calls if _tool_name(call) != ANSWER_TOOL]
    counts: dict[tuple[str, str], int] = {}
    for call in calls:
        name = call.get("name", "") if isinstance(call, dict) else getattr(call, "name", "")
        nouns = TOOL_NOUNS.get(name, ("tool call", "tool calls"))
        counts[nouns] = counts.get(nouns, 0) + 1
    parts = [f"{count} {one if count == 1 else many}" for (one, many), count in counts.items()]
    listed = parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " and " + parts[-1]
    return f"Asked for {listed}"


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
