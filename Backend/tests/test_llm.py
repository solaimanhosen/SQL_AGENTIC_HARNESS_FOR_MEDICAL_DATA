from langchain_core.messages import HumanMessage

from sql_agent.config import load_settings
from sql_agent.llm import REFUSAL_FALLBACK_BETA, build_chat_model


def _request_payload(env):
    model = build_chat_model(load_settings(env))
    # Private helper used on purpose: it returns the exact request body sent to the API,
    # so a library upgrade that changes what we send fails here rather than at runtime.
    return model._get_request_payload([HumanMessage("hi")])


def test_default_request_payload():
    p = _request_payload({})
    assert p["model"] == "claude-opus-5"
    assert p["max_tokens"] == 16_000
    assert p["output_config"] == {"effort": "high"}
    assert p["thinking"]["type"] == "adaptive"
    assert p["betas"] == [REFUSAL_FALLBACK_BETA]
    assert p["fallbacks"] == "default"
    # Opus 5 rejects sampling parameters with a 400.
    assert not {"temperature", "top_p", "top_k"} & p.keys()


def test_refusal_fallback_can_be_disabled():
    p = _request_payload({"SQL_AGENT_REFUSAL_FALLBACK": "false"})
    assert "fallbacks" not in p
    assert not p.get("betas")


def test_every_catalog_model_thinks_adaptively_at_the_chosen_effort():
    from sql_agent.models import CATALOG

    settings = load_settings({})
    for option in CATALOG:
        if option.self_hosted:
            continue  # its own request, tested below
        payload = build_chat_model(settings, model=option.id, effort="low")._get_request_payload([HumanMessage("hi")])
        assert payload["model"] == option.id
        assert payload["output_config"] == {"effort": "low"}
        # Set by us, not left to langchain-anthropic, which has no profile for some models.
        assert payload["thinking"] == {"type": "adaptive", "display": "summarized"}
        assert not {"temperature", "top_p", "top_k"} & payload.keys()
        assert ("fallbacks" in payload) == option.refusal_fallback


def test_native_structured_output_reaches_models_langchain_has_no_profile_for():
    from langchain.agents.structured_output import ProviderStrategy

    from sql_agent.answer import StructuredAnswer

    model = build_chat_model(load_settings({}), model="claude-haiku-5-5")
    bound = model.bind_tools([], **ProviderStrategy(StructuredAnswer).to_model_kwargs())
    payload = model._get_request_payload([HumanMessage("hi")], **bound.kwargs)
    assert payload["output_config"]["format"]["type"] == "json_schema"


def test_the_output_limit_can_be_lowered_for_one_run_but_never_raised():
    settings = load_settings({})

    def sent(max_tokens):
        return build_chat_model(settings, max_tokens=max_tokens)._get_request_payload([HumanMessage("hi")])["max_tokens"]

    assert sent(None) == 16_000
    assert sent(6_000) == 6_000
    assert sent(500_000) == 16_000


# Prompt caching. The request the agent really sends is read just before it would leave.


class _Sent(Exception):
    pass


def _agent_request(monkeypatch, sample_db_path, env):
    import dataclasses

    from langchain_anthropic import ChatAnthropic

    from sql_agent.agent import SqlAgent
    from sql_agent.db import ReadOnlyDatabase

    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key-never-sent")
    # The real method, also when an earlier call in the same test has already replaced it.
    original = getattr(ChatAnthropic._get_request_payload, "original", ChatAnthropic._get_request_payload)
    seen = []

    def capture(self, *args, **kwargs):
        seen.append(original(self, *args, **kwargs))
        raise _Sent()

    capture.original = original
    monkeypatch.setattr(ChatAnthropic, "_get_request_payload", capture)
    settings = dataclasses.replace(load_settings(env), db_path=sample_db_path, log_path=None)
    agent = SqlAgent(settings, db=ReadOnlyDatabase(sample_db_path, max_rows=10, timeout_seconds=5))
    try:
        agent.answer("How many patients are there?")
    except _Sent:
        pass
    assert seen, "the agent never built a request"
    return seen[0]


def _cache_marks(payload):
    """Where a request carries a cache marker: on the request, the instructions, or a tool."""
    marks = []
    if payload.get("cache_control"):
        marks.append("request")
    system = payload.get("system")
    if isinstance(system, list) and any(block.get("cache_control") for block in system if isinstance(block, dict)):
        marks.append("system")
    if any(tool.get("cache_control") for tool in payload.get("tools") or []):
        marks.append("tools")
    return marks


def test_prompt_caching_is_off_unless_asked_for():
    assert load_settings({}).prompt_caching is False
    assert load_settings({"SQL_AGENT_PROMPT_CACHING": "true"}).prompt_caching is True


def test_with_caching_off_the_request_carries_no_cache_marker(monkeypatch, sample_db_path):
    payload = _agent_request(monkeypatch, sample_db_path, {})
    assert _cache_marks(payload) == []
    assert "cache_control" not in str(payload)


def test_with_caching_on_the_instructions_the_tools_and_the_messages_are_marked(monkeypatch, sample_db_path):
    payload = _agent_request(monkeypatch, sample_db_path, {"SQL_AGENT_PROMPT_CACHING": "true"})
    assert _cache_marks(payload) == ["request", "system", "tools"]
    # One marker on the last tool caches the whole tool list, which is sent as one block.
    assert [bool(tool.get("cache_control")) for tool in payload["tools"]] == [False] * 5 + [True]
    assert payload["cache_control"] == {"type": "ephemeral", "ttl": "5m"}


def test_caching_changes_nothing_else_in_the_request(monkeypatch, sample_db_path):
    """The two arms of the comparison must differ in the cache markers alone."""
    import copy

    off = _agent_request(monkeypatch, sample_db_path, {})
    on = copy.deepcopy(_agent_request(monkeypatch, sample_db_path, {"SQL_AGENT_PROMPT_CACHING": "true"}))
    on.pop("cache_control")
    for tool in on["tools"]:
        tool.pop("cache_control", None)
    system = on["system"]
    if isinstance(system, list):
        for block in system:
            block.pop("cache_control", None)
        if isinstance(off["system"], str):
            system = "".join(block["text"] for block in system)
    on["system"] = system
    assert on == off


def _local_settings(**env):
    return load_settings({"SQL_AGENT_LOCAL_MODEL_URL": "http://127.0.0.1:11435", **env})


def test_a_self_hosted_model_is_sent_only_what_its_server_understands():
    from sql_agent.llm import LOCAL_MAX_TOKENS, LOCAL_THINKING, LOCAL_TIMEOUT_SECONDS
    from sql_agent.models import CATALOG

    settings = _local_settings()
    local = [option for option in CATALOG if option.self_hosted]
    assert {option.id for option in local} == {"qwen3.8-27b-local", "glm-4.7-flash-local"}
    for option in local:
        model = build_chat_model(settings, model=option.id, effort="high")
        payload = model._get_request_payload([HumanMessage("hi")])
        # The alias on the server is the catalog id, so the name sent is the name served.
        assert payload["model"] == option.id
        assert payload["thinking"] == LOCAL_THINKING
        assert payload["max_tokens"] == LOCAL_MAX_TOKENS
        # No Anthropic-only fields: betas, the refusal fallback, effort, cache markers.
        assert not {"betas", "fallbacks", "output_config", "cache_control"} & payload.keys()
        assert model.anthropic_api_url == "http://127.0.0.1:11435"
        assert model.default_request_timeout == LOCAL_TIMEOUT_SECONDS
        assert model.max_retries == 0, "a lost generation is asked again by the evaluation, never twice silently"
        assert model.anthropic_api_key.get_secret_value(), "the client refuses to send a request without a key"


def test_a_self_hosted_output_limit_is_its_own_and_can_only_go_down():
    settings = _local_settings()

    def sent(max_tokens):
        model = build_chat_model(settings, model="glm-4.7-flash-local", max_tokens=max_tokens)
        return model._get_request_payload([HumanMessage("hi")])["max_tokens"]

    assert sent(None) == 12_000
    assert sent(5_000) == 5_000
    assert sent(50_000) == 12_000


def test_a_self_hosted_model_is_never_built_without_its_server():
    import pytest

    with pytest.raises(ValueError, match="SQL_AGENT_LOCAL_MODEL_URL"):
        build_chat_model(load_settings({}), model="qwen3.8-27b-local")


def test_the_claude_request_is_unchanged_when_a_local_server_is_set():
    assert _request_payload({"SQL_AGENT_LOCAL_MODEL_URL": "http://127.0.0.1:11435"}) == _request_payload({})
    claude = build_chat_model(_local_settings(), model="claude-haiku-5-5")
    assert claude.anthropic_api_url != "http://127.0.0.1:11435"
