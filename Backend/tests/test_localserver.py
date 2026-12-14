"""The self-hosted model server check, against a stand-in server. No network."""

import httpx
import pytest

from sql_agent import localserver

URL = "http://127.0.0.1:11435"
SHOWN = {
    "details": {
        "parent_model": "qwen3.8:27b-q8_0",
        "family": "qwen38",
        "parameter_size": "27.8B",
        "quantization_level": "Q8_0",
        "format": "gguf",
    },
    "parameters": "temperature 0.6\ntop_p 0.95",
    "modelfile": "FROM /usr/share/ollama/.ollama/models/blobs/sha256-0123456789abcdef0123\n",
}


def _server(version=200, show=200, shown=SHOWN, seen=None):
    def handle(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append((request.method, request.url.path, request.content))
        if request.url.path == "/api/version":
            return httpx.Response(version, json={"version": "0.15.2"})
        if request.url.path == "/api/show":
            return httpx.Response(show, json=shown if show == 200 else {"error": "model not found"})
        return httpx.Response(404)

    return httpx.MockTransport(handle)


def test_the_server_and_the_model_behind_the_alias_are_read_from_the_server():
    seen = []
    found = localserver.check(URL, "qwen3.8-27b-local", transport=_server(seen=seen))
    assert found == {
        "url": URL,
        "server_version": "0.15.2",
        "model": "qwen3.8-27b-local",
        "parent_model": "qwen3.8:27b-q8_0",
        "family": "qwen38",
        "parameter_size": "27.8B",
        "quantization": "Q8_0",
        "format": "gguf",
        "digest": "0123456789abcdef0123",
        "parameters": "temperature 0.6\ntop_p 0.95",
    }
    assert seen[0][:2] == ("GET", "/api/version")
    assert seen[1][:2] == ("POST", "/api/show") and b"qwen3.8-27b-local" in seen[1][2]


def test_a_missing_model_says_how_to_create_the_alias():
    with pytest.raises(localserver.LocalServerError, match="ollama cp <tag> glm-4.7-flash-local"):
        localserver.check(URL, "glm-4.7-flash-local", transport=_server(show=404))


def test_an_unreachable_or_broken_server_is_one_clear_error():
    def refuse(request):
        raise httpx.ConnectError("connection refused")

    with pytest.raises(localserver.LocalServerError, match="could not be reached"):
        localserver.check(URL, "glm-4.7-flash-local", transport=httpx.MockTransport(refuse))
    with pytest.raises(localserver.LocalServerError, match="could not be reached"):
        localserver.check(URL, "glm-4.7-flash-local", transport=_server(version=500))
    with pytest.raises(localserver.LocalServerError, match="unexpected answer"):
        localserver.check(URL, "glm-4.7-flash-local", transport=_server(show=500))


def test_no_server_set_is_refused_before_any_request():
    with pytest.raises(localserver.LocalServerError, match="SQL_AGENT_LOCAL_MODEL_URL is not set"):
        localserver.check("", "glm-4.7-flash-local")


def _tags(models, status=200):
    return httpx.MockTransport(lambda request: httpx.Response(status, json={"models": models}))


def test_the_models_held_are_read_with_and_without_their_latest_tag():
    held = localserver.held_models(URL, transport=_tags([{"name": "glm-4.7-flash-local:latest", "model": "glm-4.7-flash-local:latest"}, {"name": "glm-4.7-flash:q4_K_M"}]))
    assert {"glm-4.7-flash-local", "glm-4.7-flash-local:latest", "glm-4.7-flash:q4_K_M"} == held


def test_a_server_that_is_down_or_unset_holds_nothing():
    def refuse(request):
        raise httpx.ConnectError("connection refused")

    assert localserver.held_models(URL, transport=httpx.MockTransport(refuse)) == frozenset()
    assert localserver.held_models(URL, transport=_tags([], status=500)) == frozenset()
    assert localserver.held_models("") == frozenset()


def test_the_list_is_asked_again_only_after_half_a_minute():
    now, asked = [0.0], []

    def fetch(url):
        asked.append(now[0])
        return frozenset({f"model-{len(asked)}"})

    held = localserver.HeldModels(URL, fetch=fetch, clock=lambda: now[0])
    assert held.get() == {"model-1"}
    now[0] = 29.0
    assert held.get() == {"model-1"} and asked == [0.0]
    now[0] = 30.0
    assert held.get() == {"model-2"} and asked == [0.0, 30.0]
    assert localserver.HeldModels("", fetch=fetch).get() == frozenset() and len(asked) == 2
