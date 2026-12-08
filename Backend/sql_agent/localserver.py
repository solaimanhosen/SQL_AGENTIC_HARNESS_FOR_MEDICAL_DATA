"""What a self-hosted model server is serving, read from the server itself (Ollama's API).

Used before an evaluation run on a self-hosted model, so a missing server or model stops the
run at once instead of failing every question, and recorded in the run, so the archive says
exactly which model file and settings answered. See Documents/local-models.md.

    GET  {url}/api/version             -> {"version": "..."}
    POST {url}/api/show {"model": id}  -> details, model_info, parameters, modelfile

The model id in models.py is an alias on the server (made with `ollama cp`), so the
quantisation behind it is whatever the server holds; this module reads it rather than
assuming it.
"""

from __future__ import annotations

import re
import threading
import time
from collections.abc import Callable

import httpx

TIMEOUT_SECONDS = 15.0
# Asking which models the server holds happens when the picker loads, so it must be quick.
LIST_TIMEOUT_SECONDS = 2.0
# How long that answer is reused before the server is asked again.
LIST_TTL_SECONDS = 30.0


class LocalServerError(RuntimeError):
    """The self-hosted model server could not be reached, or does not hold the model."""


def check(url: str, model_id: str, *, transport: httpx.BaseTransport | None = None) -> dict:
    """The server's version and the model's details, or LocalServerError.

    `transport` is for tests, which never reach a network.
    """
    if not url:
        raise LocalServerError("SQL_AGENT_LOCAL_MODEL_URL is not set, so there is no self-hosted model server.")
    try:
        with httpx.Client(base_url=url, timeout=TIMEOUT_SECONDS, transport=transport) as client:
            version = client.get("/api/version")
            version.raise_for_status()
            shown = client.post("/api/show", json={"model": model_id})
    except httpx.HTTPError as exc:
        raise LocalServerError(f"The self-hosted model server at {url} could not be reached: {exc}") from exc
    if shown.status_code == 404:
        raise LocalServerError(
            f"The server at {url} has no model called {model_id}. Create it there with "
            f"`ollama cp <tag> {model_id}`, as Documents/local-models.md describes."
        )
    try:
        shown.raise_for_status()
        info = shown.json()
        server_version = version.json().get("version", "")
    except (httpx.HTTPError, ValueError) as exc:
        raise LocalServerError(f"The server at {url} gave an unexpected answer about {model_id}: {exc}") from exc
    details = info.get("details") or {}
    return {
        "url": url,
        "server_version": server_version,
        "model": model_id,
        "parent_model": details.get("parent_model", ""),
        "family": details.get("family", ""),
        "parameter_size": details.get("parameter_size", ""),
        "quantization": details.get("quantization_level", ""),
        "format": details.get("format", ""),
        "digest": _digest(info),
        "parameters": info.get("parameters", ""),
    }


def _digest(info: dict) -> str:
    """The model file's digest, from the FROM line of its modelfile, when the server shows it."""
    found = re.search(r"sha256[-:]([0-9a-f]{12,64})", info.get("modelfile", "") or "")
    return found.group(1) if found else ""


def held_models(url: str, *, transport: httpx.BaseTransport | None = None) -> frozenset[str]:
    """The model names the server holds (GET /api/tags), or none when it cannot be reached.

    Ollama names a model with its tag, such as "glm-4.7-flash-local:latest"; the name without
    ":latest" is included too, since that is how models.py names an alias.
    """
    if not url:
        return frozenset()
    try:
        with httpx.Client(base_url=url, timeout=LIST_TIMEOUT_SECONDS, transport=transport) as client:
            response = client.get("/api/tags")
            response.raise_for_status()
            models = response.json().get("models") or []
    except (httpx.HTTPError, ValueError, AttributeError):
        return frozenset()
    names: set[str] = set()
    for model in models:
        for key in ("name", "model"):
            name = model.get(key) if isinstance(model, dict) else None
            if name:
                names.update({name, name.removesuffix(":latest")})
    return frozenset(names)


class HeldModels:
    """Which models the server holds, asked at most every LIST_TTL_SECONDS.

    The service asks this whenever the picker loads or a question names a self-hosted model,
    so a model pulled or removed on the server shows up within half a minute, without a
    restart, and a server that is down offers nothing rather than models that would fail.
    """

    def __init__(
        self,
        url: str,
        *,
        fetch: Callable[[str], frozenset[str]] = held_models,
        clock: Callable[[], float] = time.monotonic,
        ttl: float = LIST_TTL_SECONDS,
    ) -> None:
        self.url = url
        self._fetch = fetch
        self._clock = clock
        self._ttl = ttl
        self._lock = threading.Lock()
        self._names: frozenset[str] = frozenset()
        self._at: float | None = None

    def get(self) -> frozenset[str]:
        if not self.url:
            return frozenset()
        with self._lock:
            now = self._clock()
            if self._at is None or now - self._at >= self._ttl:
                self._names = self._fetch(self.url)
                self._at = now
            return self._names
