"""Factory for the Claude chat model used by the agent (see Documents/decisions/0001)."""

from __future__ import annotations

from langchain_anthropic import ChatAnthropic

from .config import Settings
from .models import find_model

# If Claude's safety classifiers decline a request, the API re-runs it on a fallback
# model inside the same call instead of returning an empty refusal. "default" lets
# Anthropic pick the fallback by refusal category, so no model list needs maintaining.
REFUSAL_FALLBACK_BETA = "server-side-fallback-2026-07-01"


# Sent to every model, so they all think the same way. langchain-anthropic sets this itself
# only for models it has a profile for, and in 1.7.4 Sonnet 5.5 and Haiku 5.5 have none.
ADAPTIVE_THINKING = {"type": "adaptive", "display": "summarized"}

# Self-hosted models (provider "local" in models.py) are reached through the server's
# Anthropic-compatible Messages endpoint. That endpoint knows thinking only as on or off
# (budget_tokens is accepted and ignored), and has no betas, fallbacks, effort or caching.
LOCAL_THINKING = {"type": "enabled", "budget_tokens": 8_000}
# Output limit for one call of a self-hosted model: room for its thinking and the answer.
# The server's context window (49,152 in Documents/local-models.md) holds this plus the prompt.
LOCAL_MAX_TOKENS = 12_000
# A self-hosted model generates more slowly than the API. A call that takes longer than this
# is treated as lost; it is never retried silently, so a long generation is not paid twice.
LOCAL_TIMEOUT_SECONDS = 900.0
# The local server ignores keys, but the client refuses to send a request without one.
LOCAL_PLACEHOLDER_KEY = "not-used-by-a-local-server"


def build_chat_model(
    settings: Settings, *, model: str | None = None, effort: str | None = None, max_tokens: int | None = None
) -> ChatAnthropic:
    """Return a ChatAnthropic client for one run.

    `model` and `effort` are the choice for this question; either left out falls back to
    the settings, which hold the defaults. They should already have been checked against the
    catalog (models.resolve_choice).

    max_tokens is always explicit. Left unset, langchain-anthropic would request the
    model's full 128K output cap, which is too large for non-streaming calls. A caller may
    lower it for one run, such as to what is left of a person's usage limit, never raise it.
    """
    model = model or settings.model
    option = find_model(model)
    if option is not None and option.self_hosted:
        return _build_local_model(settings, model, max_tokens)
    kwargs: dict = {}
    if settings.refusal_fallback and (option is None or option.refusal_fallback):
        kwargs["betas"] = [REFUSAL_FALLBACK_BETA]
        kwargs["model_kwargs"] = {"fallbacks": "default"}

    return ChatAnthropic(
        model=model,
        max_tokens=settings.max_tokens if max_tokens is None else max(1, min(settings.max_tokens, max_tokens)),
        reasoning_effort=effort or settings.effort,
        thinking=ADAPTIVE_THINKING,
        **kwargs,
    )


def _build_local_model(settings: Settings, model: str, max_tokens: int | None) -> ChatAnthropic:
    """A client for a self-hosted model, pointed at SQL_AGENT_LOCAL_MODEL_URL.

    Only what the server's Messages endpoint understands is sent: thinking switched on, and
    an output limit. The base URL and key are passed explicitly, so ANTHROPIC_BASE_URL in the
    environment can never send a Claude request to the local server, or the reverse.
    """
    if not settings.local_model_url:
        raise ValueError(f"{model} is self-hosted, but SQL_AGENT_LOCAL_MODEL_URL is not set.")
    ceiling = min(settings.max_tokens, LOCAL_MAX_TOKENS)
    return ChatAnthropic(
        model=model,
        base_url=settings.local_model_url,
        api_key=LOCAL_PLACEHOLDER_KEY,
        max_tokens=ceiling if max_tokens is None else max(1, min(ceiling, max_tokens)),
        thinking=LOCAL_THINKING,
        default_request_timeout=LOCAL_TIMEOUT_SECONDS,
        max_retries=0,
    )
