from sql_agent.steps import (
    MAX_RUN_TEXT_CHARS,
    PREVIEW_CELL_CHARS,
    PREVIEW_COLUMNS,
    PREVIEW_ROWS,
    StepRecorder,
    clip,
    preview_table,
)


def _recorder():
    reported = []
    ticks = iter(range(0, 1000))
    recorder = StepRecorder(reported.append, clock=lambda: next(ticks) / 1000)
    return recorder, reported


def test_steps_are_numbered_in_the_order_they_start():
    recorder, reported = _recorder()
    first = recorder.begin("sql", "SELECT 1", status="running", tool="run_sql")
    second = recorder.begin("reasoning", "Counting.")
    assert (first, second) == (1, 2)
    assert reported[0] == {
        "id": 1,
        "kind": "sql",
        "detail": "SELECT 1",
        "status": "running",
        "tool": "run_sql",
        "at_ms": 1,
    }
    assert [step["id"] for step in recorder.snapshot()] == [1, 2]


def test_a_changed_step_is_reported_whole_with_the_same_id():
    recorder, reported = _recorder()
    step = recorder.begin("sql", "SELECT 1", status="running")
    recorder.update(step, status="ok", row_count=1, truncated=None)
    assert reported[-1] == {"id": 1, "kind": "sql", "detail": "SELECT 1", "status": "ok", "row_count": 1, "at_ms": 1}
    assert len(recorder.snapshot()) == 1


def test_a_field_left_as_none_is_not_recorded():
    recorder, reported = _recorder()
    recorder.begin("sql", "SELECT 1", retry=None, error=None)
    assert "retry" not in reported[0] and "error" not in reported[0]


def test_changing_a_step_that_was_never_started_does_nothing():
    recorder, reported = _recorder()
    recorder.update(7, status="ok")
    assert reported == [] and recorder.snapshot() == ()


def test_what_is_reported_is_a_copy():
    recorder, reported = _recorder()
    step = recorder.begin("sql", "SELECT 1")
    reported[0]["detail"] = "changed by the reader"
    recorder.snapshot()[0]["detail"] = "changed again"
    recorder.update(step, status="ok")
    assert reported[-1]["detail"] == "SELECT 1"


def test_a_recorder_with_no_listener_still_keeps_the_steps():
    recorder = StepRecorder()
    recorder.begin("turn", "Wrote the answer")
    assert [step["kind"] for step in recorder.snapshot()] == ["turn"]


def test_long_text_is_cut_with_a_mark():
    assert clip("short", 10) == "short"
    cut = clip("a" * 50, 10)
    assert len(cut) == 10 and cut.endswith("…")


def test_the_models_words_are_capped_across_one_question():
    recorder = StepRecorder()
    assert recorder.allow_text(MAX_RUN_TEXT_CHARS - 10) == MAX_RUN_TEXT_CHARS - 10
    assert recorder.allow_text(50) == 10
    assert recorder.allow_text(50) == 0


def test_a_preview_is_the_first_rows_with_long_text_cut():
    columns = ("id", "note", "amount", "blob", "missing")
    rows = tuple((n, "x" * 200, 1.5, b"\x00\x01", None) for n in range(PREVIEW_ROWS + 3))
    shown, preview = preview_table(columns, rows)
    assert shown == list(columns)
    assert len(preview) == PREVIEW_ROWS
    assert preview[0][0] == 0 and preview[0][2] == 1.5 and preview[0][4] is None
    assert len(preview[0][1]) == PREVIEW_CELL_CHARS and preview[0][1].endswith("…")
    assert preview[0][3] == "<2 bytes>"


def test_a_preview_of_a_wide_result_keeps_the_first_columns():
    columns = tuple(f"c{n}" for n in range(PREVIEW_COLUMNS + 5))
    shown, preview = preview_table(columns, (tuple(range(PREVIEW_COLUMNS + 5)),))
    assert shown == list(columns[:PREVIEW_COLUMNS])
    assert preview == [list(range(PREVIEW_COLUMNS))]
