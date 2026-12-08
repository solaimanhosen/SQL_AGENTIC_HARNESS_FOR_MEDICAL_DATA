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

import httpx

TIMEOUT_SECONDS = 15.0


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
