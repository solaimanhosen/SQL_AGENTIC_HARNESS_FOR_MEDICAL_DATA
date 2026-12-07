"""What the agent did, one step at a time, as the person asking is shown it.

A step is one action: a model call, a thinking summary, a remark, or a tool call. It is a
plain dictionary so the service can send and store it as it is:

    {"id": 3, "kind": "sql", "detail": "SELECT ...", "status": "ok", "tool": "run_sql",
     "input": {"query": "SELECT ..."}, "sql": "SELECT ...", "query_number": 1,
     "row_count": 8, "elapsed_ms": 2.1, "columns": ["n"], "preview": [[8]], "at_ms": 412}

A step is reported when it starts and again each time it changes, always whole and always
with the same `id`, so a reader replaces what it had. Everything exact in a tool's step,
such as its SQL, its row count and its first rows, is written by our own code from what
actually ran. Only `reasoning` and `note` steps carry the model's words, and those are its
own account, not checked against anything.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Sequence
from typing import Any

# The kinds a reader may be sent. sql_result and sql_error are how results and failures
# were recorded before a step carried its own outcome, and stored conversations hold them.
STEP_KINDS = (
    "turn",
    "reasoning",
    "note",
    "sql",
    "analysis",
    "describe_table",
    "lookup_definition",
    "sql_result",
    "sql_error",
)

# The model's words in one step, and in all the steps of one question. A summary of
# thinking can run long, and steps are stored with the conversation.
MAX_TEXT_CHARS = 4_000
MAX_RUN_TEXT_CHARS = 20_000

# A preview is the start of a result, enough to see its shape. The full rows are with the
# answer's queries, which is what a citation points at.
PREVIEW_ROWS = 5
PREVIEW_COLUMNS = 20
PREVIEW_CELL_CHARS = 80


def clip(text: str, limit: int = MAX_TEXT_CHARS) -> str:
    """The text, cut to `limit` characters with a mark where it was cut."""
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def preview_cell(value: Any) -> Any:
    """One value as it is shown in a preview: numbers as they are, text cut short."""
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, (bytes, bytearray, memoryview)):
        return f"<{len(value)} bytes>"
    return clip(str(value), PREVIEW_CELL_CHARS)


def preview_table(columns: Sequence[str], rows: Sequence[Sequence[Any]]) -> tuple[list[str], list[list[Any]]]:
    """The first columns and rows of a result, small enough to send with every step."""
    shown = list(columns[:PREVIEW_COLUMNS])
    return shown, [[preview_cell(value) for value in row[: len(shown)]] for row in rows[:PREVIEW_ROWS]]


class StepRecorder:
    """Numbers the steps of one question and reports each one as it starts and changes.

    Tool calls run in parallel threads, and the model's output is read on another, so every
    method takes the lock. `on_step` is called with a copy of the whole step each time.
    """

    def __init__(
        self,
        on_step: Callable[[dict], None] | None = None,
        *,
        clock: Callable[[], float] = time.perf_counter,
    ) -> None:
        self.on_step = on_step
        self._clock = clock
        self._started = clock()
        self._lock = threading.Lock()
        self._steps: dict[int, dict] = {}
        self._text_chars = 0

    def begin(self, kind: str, detail: str = "", **fields: Any) -> int:
        """Record a new step and return its id. Fields left as None are not recorded."""
        with self._lock:
            step_id = len(self._steps) + 1
            step = {"id": step_id, "kind": kind, "detail": detail}
            step.update({name: value for name, value in fields.items() if value is not None})
            step["at_ms"] = round((self._clock() - self._started) * 1000)
            self._steps[step_id] = step
            self._report(step)
            return step_id

    def update(self, step_id: int, **fields: Any) -> None:
        """Change a step and report it again. An unknown id is ignored."""
        with self._lock:
            step = self._steps.get(step_id)
            if step is None:
                return
            step.update({name: value for name, value in fields.items() if value is not None})
            self._report(step)

    def allow_text(self, wanted: int) -> int:
        """How many more characters of the model's words this question may still record."""
        with self._lock:
            allowed = max(0, min(wanted, MAX_RUN_TEXT_CHARS - self._text_chars))
            self._text_chars += allowed
            return allowed

    def snapshot(self) -> tuple[dict, ...]:
        """Every step so far, in the order they started, as copies."""
        with self._lock:
            return tuple(dict(step) for step in self._steps.values())

    def _report(self, step: dict) -> None:
        if self.on_step is not None:
            self.on_step(dict(step))
