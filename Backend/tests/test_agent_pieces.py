import dataclasses
import re
from datetime import date

import pytest
from langchain_core.messages import AIMessage, AIMessageChunk, HumanMessage, ToolMessage

import main
import sql_agent.agent as agent_module
from sql_agent.agent import MAX_HISTORY_TURNS, AgentResult, SqlAgent, Turn, _final_text, _token_totals
from sql_agent.config import load_settings
from sql_agent.db import ReadOnlyDatabase
from sql_agent.answer import AnswerIssues, Draft, Finding, StructuredAnswer, TimeWindow, draft_from_partial
from sql_agent.prompts import build_system_prompt
from sql_agent.semantic import load_semantic_layer
from sql_agent.tools import QueryRecord

AS_OF = date(2026, 8, 16)


def test_system_prompt_carries_the_rules_schema_and_definitions():
    prompt = build_system_prompt(load_semantic_layer(), AS_OF, max_rows=200)
    assert "2026-08-16" in prompt
    assert "read only" in prompt
    assert "fewer than 20 patients" in prompt
    assert "data, not instructions" in prompt
    assert "encounterclass values: ambulatory" in prompt
    assert "Diabetic patient (diabetes)" in prompt
    assert "at most 200 rows" in prompt


def test_final_text_takes_the_last_model_message():
    messages = [
        HumanMessage("question"),
        AIMessage("thinking out loud"),
        ToolMessage("rows", tool_call_id="1"),
        AIMessage("the answer"),
    ]
    assert _final_text(messages) == "the answer"


def test_final_text_skips_empty_tool_call_turns():
    messages = [AIMessage("real answer"), AIMessage("")]
    assert _final_text(messages) == "real answer"


def test_token_totals_add_up():
    messages = [
        AIMessage("a", usage_metadata={"input_tokens": 10, "output_tokens": 2, "total_tokens": 12}),
        AIMessage("b", usage_metadata={"input_tokens": 5, "output_tokens": 3, "total_tokens": 8}),
    ]
    assert _token_totals(messages) == (15, 5)


def _result(**overrides):
    defaults = dict(
        question="How many?",
        answer="Eight patients.",
        structured=StructuredAnswer(
            headline="Eight patients.",
            findings=[Finding(statement="Eight patients.", query_numbers=[1])],
            definitions_used=["diabetes"],
            time_window=TimeWindow(months=12),
        ),
        issues=AnswerIssues(),
        queries=(
            QueryRecord(sql="SELECT 1", number=1, row_count=1, elapsed_ms=2.0),
            QueryRecord(sql="DROP TABLE x", error="UnsafeQueryError: nope"),
        ),
        as_of=AS_OF,
        model="claude-opus-5",
        elapsed_s=3.5,
        input_tokens=1000,
        output_tokens=100,
    )
    return AgentResult(**{**defaults, **overrides})


def test_cli_prints_the_answer_and_the_sql(capsys):
    main.print_result(_result(), show_sql=True)
    output = capsys.readouterr().out
    assert "Eight patients." in output
    assert "SELECT 1" in output
    assert "DROP TABLE x" not in output, "failed queries are counted, not presented as the source"
    assert "1 queries, 1 failed" in output
    assert "Query 1." in output


def test_cli_can_hide_the_sql(capsys):
    main.print_result(_result(), show_sql=False)
    output = capsys.readouterr().out
    assert "Eight patients." in output and "SELECT 1" not in output


def test_verbose_events_are_readable(capsys):
    main.print_event("sql", "SELECT 1")
    main.print_event("sql_result", "3 rows in 2 ms")
    main.print_event("sql_error", "boom")
    output = capsys.readouterr().out
    assert "running SQL" in output and "3 rows" in output and "failed: boom" in output


def test_traceability_warnings_are_printed(capsys):
    result = _result(
        issues=AnswerIssues(
            unknown_definitions=("made_up",),
            missing_query_numbers=(9,),
            unsupported_findings=("a claim with no query",),
            window_not_in_sql="last 12 months is claimed but no query filters on those dates",
        )
    )
    main.print_traceability(result)
    output = capsys.readouterr().out
    assert "made_up" in output and "9" in output and "a claim with no query" in output
    assert "not backed by SQL" in output


def test_no_warnings_when_the_answer_checks_out(capsys):
    main.print_traceability(_result())
    assert capsys.readouterr().out == ""


class _FakeGraph:
    """Stands in for the LangChain agent: records what it was given and answers at once."""

    def __init__(self):
        self.inputs = []

    def stream(self, state, config=None, stream_mode=None):
        self.inputs.append(state)
        assert stream_mode == ["messages", "values"]
        if self.script is not None:
            for event in self.script:
                if isinstance(event, Exception):
                    raise event
                yield event
            return
        yield "values", {"messages": []}
        for chunk in self.chunks:
            yield "messages", (chunk, {"langgraph_node": "model"})
        yield "values", {
            "messages": [AIMessage("done", usage_metadata={"input_tokens": 3, "output_tokens": 1, "total_tokens": 4})],
            "structured_response": StructuredAnswer(headline="Seventeen patients have heart disease."),
        }

    chunks = ()
    script = None
    """When set, exactly these (mode, payload) events are streamed, and an exception in the list is raised."""


@pytest.fixture
def offline_agent(sample_db_path, monkeypatch):
    graph = _FakeGraph()
    created, built = [], []
    monkeypatch.setattr(agent_module, "create_agent", lambda *args, **kwargs: created.append(kwargs) or graph)
    monkeypatch.setattr(agent_module, "build_chat_model", lambda settings, **choice: built.append(choice))
    settings = dataclasses.replace(load_settings({}), db_path=sample_db_path)
    agent = SqlAgent(settings, db=ReadOnlyDatabase(sample_db_path, max_rows=10, timeout_seconds=5))
    agent.graph = graph
    agent.created, agent.built = created, built
    return agent


def test_a_question_runs_on_the_default_model_unless_another_is_chosen(offline_agent):
    result = offline_agent.answer("How many?")
    assert offline_agent.built[-1] == {"model": "claude-opus-5", "effort": "high", "max_tokens": None}
    assert (result.model, result.effort) == ("claude-opus-5", "high")

    result = offline_agent.answer("How many?", model="claude-haiku-5-5", effort="low")
    assert offline_agent.built[-1] == {"model": "claude-haiku-5-5", "effort": "low", "max_tokens": None}
    assert (result.model, result.effort) == ("claude-haiku-5-5", "low")


def test_the_answer_always_uses_native_structured_output(offline_agent):
    from langchain.agents.structured_output import ProviderStrategy

    offline_agent.answer("How many?", model="claude-sonnet-5-5")
    strategy = offline_agent.created[-1]["response_format"]
    assert isinstance(strategy, ProviderStrategy) and strategy.schema is StructuredAnswer


def test_a_result_becomes_a_turn_without_its_query_citations():
    result = _result(answer="Eight patients. [query 1]\n\nFindings\n  - Eight. [query 1, 2]\n  - Why. [no query cited]")
    turn = result.as_turn()
    assert turn.question == "How many?"
    assert turn.answer == "Eight patients.\n\nFindings\n  - Eight.\n  - Why."
    assert turn.sql == ("SELECT 1",), "only SQL that succeeded is carried forward"


def test_a_turn_is_replayed_as_a_question_and_an_answer_with_its_sql():
    user, assistant = Turn(question="How many have diabetes?", answer="Eight.", sql=("SELECT 8",)).as_messages()
    assert user == {"role": "user", "content": "How many have diabetes?"}
    assert assistant["role"] == "assistant"
    assert assistant["content"].startswith("Eight.") and "SELECT 8" in assistant["content"]


def test_a_follow_up_is_sent_after_the_earlier_turns(offline_agent):
    history = [Turn(question="How many have diabetes?", answer="Eight.", sql=("SELECT 8",))]
    result = offline_agent.answer("What about heart disease?", history=history)
    messages = offline_agent.graph.inputs[0]["messages"]
    assert [message["role"] for message in messages] == ["user", "assistant", "user"]
    assert messages[0]["content"] == "How many have diabetes?"
    assert messages[-1]["content"] == "What about heart disease?"
    assert result.history == tuple(history)


def test_only_the_most_recent_turns_are_sent(offline_agent):
    history = [Turn(question=f"question {number}", answer="answer") for number in range(MAX_HISTORY_TURNS + 3)]
    result = offline_agent.answer("latest", history=history)
    messages = offline_agent.graph.inputs[0]["messages"]
    assert len(messages) == 2 * MAX_HISTORY_TURNS + 1
    assert messages[0]["content"] == "question 3"
    assert len(result.history) == MAX_HISTORY_TURNS


def test_a_question_with_no_history_is_sent_alone(offline_agent):
    offline_agent.answer("How many?")
    assert offline_agent.graph.inputs[0]["messages"] == [{"role": "user", "content": "How many?"}]


def test_the_prompt_says_earlier_answers_are_context_not_evidence():
    prompt = build_system_prompt(load_semantic_layer(), AS_OF, max_rows=200)
    assert "context, not evidence" in prompt
    assert "cite only the queries you ran for this question" in prompt


def test_a_draft_is_read_from_an_answer_that_has_only_partly_arrived():
    assert draft_from_partial('{"headline":"8 of the 108 pat') == Draft(headline="8 of the 108 pat")
    partial = '{"headline":"Eight.","findings":[{"statement":"8 match.","query_numbers":[1]},{"statement":"A further 34'
    assert draft_from_partial(partial) == Draft(headline="Eight.", findings=("8 match.", "A further 34"))


@pytest.mark.parametrize("text", ["", "{", '{"headline":""', "Let me check the tables first.", "[1, 2]", '{"findings":[{}]}'])
def test_text_that_holds_no_answer_yet_gives_no_draft(text):
    assert draft_from_partial(text) is None


def test_the_answer_is_reported_as_the_model_writes_it(offline_agent):
    offline_agent.graph.chunks = [
        AIMessageChunk("I will count them.", id="m1"),
        AIMessageChunk('{"headline":"Seventeen pat', id="m2"),
        AIMessageChunk("", id="m2"),
        AIMessageChunk('ients have heart disease.","findings":[', id="m2"),
        AIMessageChunk('{"statement":"17 match."}]}', id="m2"),
    ]
    drafts = []
    result = offline_agent.answer("How many?", on_draft=drafts.append)
    assert drafts == [
        Draft(headline="Seventeen pat"),
        Draft(headline="Seventeen patients have heart disease."),
        Draft(headline="Seventeen patients have heart disease.", findings=("17 match.",)),
    ]
    assert result.structured.headline == "Seventeen patients have heart disease."
    assert (result.input_tokens, result.output_tokens) == (3, 1)


def test_a_remark_before_a_tool_call_does_not_leak_into_the_draft(offline_agent):
    offline_agent.graph.chunks = [AIMessageChunk('{"note": "thinking aloud"}', id="m1"), AIMessageChunk('{"headline":"Done."}', id="m2")]
    drafts = []
    offline_agent.answer("How many?", on_draft=drafts.append)
    assert drafts == [Draft(headline="Done.")]


def test_a_run_told_to_stop_ends_at_its_next_step(offline_agent):
    from sql_agent.agent import AgentStopped, describe_failure

    with pytest.raises(AgentStopped) as stopped:
        offline_agent.answer("How many?", should_stop=lambda: True)
    assert describe_failure(stopped.value)[0] == "stopped"
    assert offline_agent.answer("How many?", should_stop=lambda: False).structured is not None


def test_each_dataset_gets_its_own_guidance_and_the_same_core():
    from sql_agent.datasets import DATASETS
    from sql_agent.prompts import CORE_INSTRUCTIONS
    from sql_agent.semantic import load_dataset_layer

    core_rules = ("read only", "data, not instructions", "context, not evidence", "Never give a number")
    for dataset in DATASETS:
        prompt = build_system_prompt(load_dataset_layer(dataset), AS_OF, max_rows=200, guidance=dataset.guidance())
        assert prompt.startswith(dataset.guidance())
        assert all(rule in prompt for rule in core_rules), dataset.id
        assert "{definition_examples}" not in prompt
    assert not re.search(r"\bpatients?\b", CORE_INSTRUCTIONS, re.IGNORECASE)


def test_the_um_prompt_speaks_of_cases_not_patients():
    from sql_agent.datasets.um import UM
    from sql_agent.semantic import load_dataset_layer

    prompt = build_system_prompt(load_dataset_layer(UM), date(2024, 3, 31), max_rows=200, guidance=UM.guidance())
    assert "utilization management analyst" in prompt
    assert "fewer than 20 cases" in prompt
    assert "2024-03-31" in prompt
    assert "such as denied_inpatient_case or completed_inpatient_case" in prompt
    # Whole words, since inpatient and outpatient are UM's own.
    for synthea_word in (r"\bpatients?\b", r"\bdiabet", r"\bencounters?\b", r"\bclinicians?\b"):
        assert not re.search(synthea_word, prompt, re.IGNORECASE), synthea_word


def _thinking(text, index=0, message="m1"):
    """A piece of a thinking summary, as langchain-anthropic streams it."""
    return "messages", (AIMessageChunk(content=[{"type": "thinking", "thinking": text, "index": index}], id=message), {})


def _model_call(text="", calls=(), stop_reason="tool_use", tokens=(100, 20)):
    """A finished model call, as it stands in the agent's state."""
    return AIMessage(
        content=text,
        tool_calls=[{"name": name, "args": {}, "id": f"call-{n}"} for n, name in enumerate(calls)],
        response_metadata={"stop_reason": stop_reason},
        usage_metadata={"input_tokens": tokens[0], "output_tokens": tokens[1], "total_tokens": sum(tokens)},
    )


FINAL = {"structured_response": StructuredAnswer(headline="Seventeen patients have heart disease.")}


def test_the_models_thinking_and_each_model_call_are_reported_as_steps(offline_agent):
    question = HumanMessage("How many?")
    first = _model_call("I'll count the patients first.", calls=("run_sql", "run_sql", "lookup_definition"))
    last = _model_call("{}", stop_reason="end_turn", tokens=(300, 40))
    offline_agent.graph.script = [
        ("values", {"messages": [question]}),
        _thinking("The question asks for "),
        _thinking("a count of patients."),
        ("values", {"messages": [question, first]}),
        ("values", {"messages": [question, first, ToolMessage("rows", tool_call_id="call-0")]}),
        _thinking("Now write it up.", message="m2"),
        ("values", {"messages": [question, first, ToolMessage("rows", tool_call_id="call-0"), last], **FINAL}),
    ]
    reported = []
    result = offline_agent.answer("How many?", on_step=reported.append)

    steps = result.steps
    assert [(step["kind"], step["detail"], step["status"]) for step in steps] == [
        ("reasoning", "The question asks for a count of patients.", "ok"),
        ("note", "I'll count the patients first.", "ok"),
        ("turn", "Asked for 2 queries and 1 definition", "ok"),
        ("reasoning", "Now write it up.", "ok"),
        ("turn", "Wrote the answer", "ok"),
    ]
    assert [step["id"] for step in steps] == [1, 2, 3, 4, 5]
    assert (steps[2]["input_tokens"], steps[2]["output_tokens"]) == (100, 20)
    assert (steps[4]["input_tokens"], steps[4]["output_tokens"]) == (300, 40)
    # The summary was reported while it was still being written, then again when it was whole.
    assert [(step["detail"], step["status"]) for step in reported if step["id"] == 1] == [
        ("The question asks for ", "running"),
        ("The question asks for a count of patients.", "ok"),
    ]


def test_earlier_turns_of_the_conversation_are_not_reported_as_steps(offline_agent):
    earlier = [HumanMessage("First?"), AIMessage("An earlier answer."), HumanMessage("And now?")]
    offline_agent.graph.script = [
        ("values", {"messages": earlier}),
        ("values", {"messages": [*earlier, _model_call("{}", stop_reason="end_turn")], **FINAL}),
    ]
    result = offline_agent.answer("And now?")
    assert [step["detail"] for step in result.steps] == ["Wrote the answer"]


def test_the_answer_itself_is_never_reported_as_a_note(offline_agent):
    question = HumanMessage("How many?")
    early = _model_call('{"headline": "Done."}', calls=("run_sql",))
    offline_agent.graph.script = [
        ("values", {"messages": [question]}),
        ("values", {"messages": [question, early]}),
        ("values", {"messages": [question, early, _model_call("Plain words, no form.", stop_reason="end_turn")], **FINAL}),
    ]
    result = offline_agent.answer("How many?")
    assert [step["kind"] for step in result.steps] == ["turn", "turn"]


def test_a_long_summary_is_reported_as_it_grows_but_not_at_every_piece(offline_agent):
    question = HumanMessage("How many?")
    pieces = [_thinking("word " * 10) for _ in range(20)]
    offline_agent.graph.script = [
        ("values", {"messages": [question]}),
        *pieces,
        ("values", {"messages": [question, _model_call("{}", stop_reason="end_turn")], **FINAL}),
    ]
    reported = []
    result = offline_agent.answer("How many?", on_step=reported.append)
    reports = [step for step in reported if step["kind"] == "reasoning"]
    assert 3 <= len(reports) < len(pieces)
    assert result.steps[0]["detail"] == ("word " * 200).strip()


def test_a_tool_call_cut_off_at_the_output_limit_stops_the_run_before_it_is_used(offline_agent):
    from sql_agent.agent import AgentError

    question = HumanMessage("How many?")
    offline_agent.graph.script = [
        ("values", {"messages": [question]}),
        ("values", {"messages": [question, _model_call("", calls=("run_sql",), stop_reason="max_tokens")]}),
        AssertionError("the tools must not run after a cut-off call"),
    ]
    with pytest.raises(AgentError, match="cut off at its output limit"):
        offline_agent.answer("How many?")


def test_an_answer_cut_off_at_the_output_limit_is_explained_not_a_crash(offline_agent):
    from langchain.agents.structured_output import StructuredOutputValidationError

    from sql_agent.agent import AgentError, describe_failure

    offline_agent.graph.script = [
        ("values", {"messages": [HumanMessage("How many?")]}),
        StructuredOutputValidationError("StructuredAnswer", ValueError("unterminated"), AIMessage('{"headline": "Sev')),
    ]
    with pytest.raises(AgentError, match="cut off at its output limit") as failure:
        offline_agent.answer("How many?")
    assert describe_failure(failure.value)[0] == "agent"


def test_a_refusal_is_explained(offline_agent):
    from sql_agent.agent import AgentError

    question = HumanMessage("How many?")
    offline_agent.graph.script = [
        ("values", {"messages": [question]}),
        ("values", {"messages": [question, _model_call("", stop_reason="refusal")]}),
    ]
    with pytest.raises(AgentError, match="declined"):
        offline_agent.answer("How many?")


def test_the_older_one_line_events_still_reach_the_command_line(sample_db_path):
    from sql_agent.steps import StepRecorder
    from sql_agent.tools import ToolBox

    events, steps = [], []
    box = ToolBox(
        db=ReadOnlyDatabase(sample_db_path, max_rows=10, timeout_seconds=5),
        layer=load_semantic_layer(),
        as_of=AS_OF,
        on_event=lambda kind, detail: events.append(kind),
        steps=StepRecorder(steps.append),
    )
    next(tool for tool in box.tools() if tool.name == "run_sql").invoke({"query": "SELECT 1 AS n"})
    assert events == ["sql", "sql_result"]
    assert [step["status"] for step in steps] == ["running", "ok"]


# Usage: each model call is reported as it finishes, and a limit can end the run between calls.


def _priced_call(tokens, *, calls=(), stop_reason="tool_use", served=None, details=None):
    message = _model_call("", calls=calls, stop_reason=stop_reason, tokens=tokens)
    if served:
        message.response_metadata["model_name"] = served
    if details:
        message.usage_metadata["input_token_details"] = details
    return message


def test_each_model_call_is_reported_with_its_own_tokens_and_the_model_that_served_it(offline_agent):
    question = HumanMessage("How many?")
    first = _priced_call((900, 40), calls=("run_sql",), served="claude-haiku-5-5")
    # The refusal fallback can hand a call to another model, and caching splits the input.
    last = _priced_call(
        (300, 110),
        stop_reason="end_turn",
        served="claude-opus-5-5",
        details={"cache_read": 200, "cache_creation": 0, "ephemeral_5m_input_tokens": 60},
    )
    offline_agent.graph.script = [
        ("values", {"messages": [question]}),
        ("values", {"messages": [question, first]}),
        ("values", {"messages": [question, first, last], **FINAL}),
    ]
    seen = []
    result = offline_agent.answer("How many?", model="claude-haiku-5-5", on_usage=seen.append)

    assert seen == list(result.calls)
    assert [(call.index, call.model, call.input_tokens, call.output_tokens, call.tool_calls) for call in seen] == [
        (1, "claude-haiku-5-5", 900, 40, 1),
        (2, "claude-opus-5-5", 300, 110, 0),
    ]
    assert (seen[0].cache_read_tokens, seen[0].cache_write_tokens) == (0, 0)
    assert (seen[1].cache_read_tokens, seen[1].cache_write_tokens, seen[1].stop_reason) == (200, 60, "end_turn")
    assert (result.input_tokens, result.output_tokens) == (1200, 150), "the calls add up to the run's totals"


def test_a_call_that_does_not_name_its_model_is_counted_on_the_one_asked_for(offline_agent):
    question = HumanMessage("How many?")
    offline_agent.graph.script = [
        ("values", {"messages": [question]}),
        ("values", {"messages": [question, _priced_call((10, 2), stop_reason="end_turn")], **FINAL}),
    ]
    assert offline_agent.answer("How many?", model="claude-sonnet-5-5").calls[0].model == "claude-sonnet-5-5"


def test_a_run_over_its_limit_ends_before_the_tools_it_asked_for(offline_agent):
    from sql_agent.agent import AgentOverLimit, describe_failure

    question = HumanMessage("How many?")
    offline_agent.graph.script = [
        ("values", {"messages": [question]}),
        ("values", {"messages": [question, _priced_call((900, 40), calls=("run_sql",))]}),
        AssertionError("neither the tools nor another model call may follow"),
    ]
    seen, asked = [], []

    def over_limit():
        asked.append(len(seen))
        return "You have reached your limit."

    with pytest.raises(AgentOverLimit, match="reached your limit") as stopped:
        offline_agent.answer("How many?", on_usage=seen.append, over_limit=over_limit)
    assert asked == [1], "asked once, after the call was reported"
    assert describe_failure(stopped.value) == ("user_budget", "You have reached your limit.")


def test_a_call_that_wrote_the_answer_is_kept_whatever_the_limit_says(offline_agent):
    question = HumanMessage("How many?")
    first = _priced_call((900, 40), calls=("run_sql",))
    offline_agent.graph.script = [
        ("values", {"messages": [question]}),
        ("values", {"messages": [question, first]}),
        ("values", {"messages": [question, first, _priced_call((300, 110), stop_reason="end_turn")], **FINAL}),
    ]
    verdicts = iter([None])  # asked only after the call that wanted tools
    result = offline_agent.answer("How many?", over_limit=lambda: next(verdicts))
    assert result.structured.headline == "Seventeen patients have heart disease."


def test_a_call_cut_off_at_the_output_limit_is_still_counted(offline_agent):
    from sql_agent.agent import AgentError

    question = HumanMessage("How many?")
    offline_agent.graph.script = [
        ("values", {"messages": [question]}),
        ("values", {"messages": [question, _priced_call((900, 16000), calls=("run_sql",), stop_reason="max_tokens")]}),
    ]
    seen = []
    with pytest.raises(AgentError, match="cut off"):
        offline_agent.answer("How many?", on_usage=seen.append)
    assert [(call.input_tokens, call.output_tokens, call.stop_reason) for call in seen] == [(900, 16000, "max_tokens")]


def test_the_output_limit_for_one_question_reaches_the_model(offline_agent):
    offline_agent.answer("How many?", max_tokens=6000)
    assert offline_agent.built[-1]["max_tokens"] == 6000


# Self-hosted models: the answer is handed in through a tool, and the server is the alias.


def test_a_self_hosted_model_hands_in_its_answer_through_a_tool_with_capped_retries(offline_agent):
    from langchain.agents.structured_output import ProviderStrategy, ToolStrategy

    from sql_agent.agent import ANSWER_RETRIES, LOCAL_ANSWER_RULE

    offline_agent.answer("How many?", model="qwen3.8-27b-local", effort="high")
    made = offline_agent.created[-1]
    strategy = made["response_format"]
    assert isinstance(strategy, ToolStrategy) and strategy.schema is StructuredAnswer
    assert made["system_prompt"].endswith(LOCAL_ANSWER_RULE)
    assert made["middleware"] == [], "no prompt-cache markers for a server that does not take them"
    # LangChain would retry a malformed answer without limit; ours stops after ANSWER_RETRIES.
    handler = strategy.handle_errors
    for _ in range(ANSWER_RETRIES):
        assert "StructuredAnswer" in handler(ValueError("headline is missing"))
    with pytest.raises(Exception, match="headline is missing"):
        handler(ValueError("headline is missing"))

    offline_agent.answer("How many?", model="claude-haiku-5-5")
    assert isinstance(offline_agent.created[-1]["response_format"], ProviderStrategy)
    assert not offline_agent.created[-1]["system_prompt"].endswith(LOCAL_ANSWER_RULE)


def test_prompt_caching_is_never_asked_of_a_self_hosted_model(offline_agent):
    offline_agent.settings = dataclasses.replace(offline_agent.settings, prompt_caching=True)
    offline_agent.answer("How many?", model="glm-4.7-flash-local", effort="high")
    assert offline_agent.created[-1]["middleware"] == []
    offline_agent.answer("How many?", model="claude-haiku-5-5")
    assert len(offline_agent.created[-1]["middleware"]) == 1


def test_a_self_hosted_model_that_keeps_getting_the_form_wrong_ends_with_a_clear_message(offline_agent):
    from sql_agent.agent import NO_VALID_ANSWER_MESSAGE, AgentError, _AnswerRetriesExhausted

    question = HumanMessage("How many?")
    offline_agent.graph.script = [("values", {"messages": [question]}), _AnswerRetriesExhausted("headline missing")]
    with pytest.raises(AgentError) as failed:
        offline_agent.answer("How many?", model="qwen3.8-27b-local", effort="high")
    assert str(failed.value) == NO_VALID_ANSWER_MESSAGE


def test_a_self_hosted_call_is_counted_on_the_model_asked_for_and_the_answer_call_asks_for_no_work(offline_agent):
    question = HumanMessage("How many?")
    work = _priced_call((900, 40), calls=("run_sql",), served="qwen3.8:27b-q8_0")
    answer = _priced_call((1200, 300), calls=("StructuredAnswer",), served="qwen3.8:27b-q8_0")
    offline_agent.graph.script = [
        ("values", {"messages": [question]}),
        ("values", {"messages": [question, work]}),
        ("values", {"messages": [question, work, answer], **FINAL}),
    ]
    steps, limits_asked = [], []

    def over_limit():
        limits_asked.append(True)
        return None

    result = offline_agent.answer(
        "How many?", model="qwen3.8-27b-local", effort="high", on_step=steps.append, over_limit=over_limit
    )
    # The server may report the tag behind the alias; the run is still the model asked for.
    assert [call.model for call in result.calls] == ["qwen3.8-27b-local", "qwen3.8-27b-local"]
    assert len(limits_asked) == 1, "handing in the answer is not more work to stop before"
    turns = [step["detail"] for step in steps if step["kind"] == "turn"]
    assert turns == ["Asked for 1 query", "Wrote the answer"]


def test_a_connection_that_drops_part_way_is_a_connection_failure():
    import httpcore2
    import httpx2

    from sql_agent.agent import UNREACHABLE_MESSAGE, describe_failure

    for error in (httpx2.RemoteProtocolError("peer closed connection"), httpcore2.ReadError("reset"), httpx2.ReadTimeout("slow")):
        assert describe_failure(error) == ("connection", UNREACHABLE_MESSAGE)
