"""The models people may choose for the agent, and how hard each may think.

The list is kept by hand, not read from the API at run time, so a model appears only after
someone has decided it belongs here. Every entry was checked against the live Models API on
21 October 2026: each accepts adaptive thinking and all five effort levels. `check_setup`
repeats that check against whatever the API says today.

Prices are USD per million tokens, from the Anthropic pricing page on the same day, at the
base rate (no batch). This is the one price table: every cost the service shows, stores or
holds a person to is worked out here, by `ModelOption.cost` and `call_cost`.

Cache-read prices were added on 7 December 2026 from the prompt caching page of the API
documentation: a read costs 0.1 times the input price, except 0.05 times on Opus 5.5 and
Sonnet 5.5 and 0.025 times on Fable 5.1. A write to the five-minute cache costs 1.25 times
the input price on every model. Haiku 5.5's prices are for prompts up to 100,000 tokens,
which every prompt here is.
"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass
from typing import Literal

VALID_EFFORTS = ("low", "medium", "high", "xhigh", "max")

# Writing to the five-minute prompt cache costs this many times the input price.
CACHE_WRITE_MULTIPLIER = 1.25


@dataclass(frozen=True)
class ModelOption:
    id: str
    label: str
    description: str
    input_price: float
    """USD per million input tokens."""
    output_price: float
    """USD per million output tokens."""
    efforts: tuple[str, ...] = VALID_EFFORTS
    default_effort: str = "high"
    admin_only: bool = False
    """Offered only to admins, for cost. Before accounts exist nobody is an admin."""
    evaluated: str | None = None
    """The evaluation result on this model, as people should read it, or None if not run."""
    refusal_fallback: bool = True
    """Whether the API accepts the server-side refusal fallback for this model."""
    cache_read_price: float | None = None
    """USD per million input tokens read from the prompt cache. None for a model whose price
    has not been looked up; such tokens are then charged at the full input price, which can
    only overstate. There are none unless SQL_AGENT_PROMPT_CACHING is on."""
    provider: Literal["anthropic", "local"] = "anthropic"
    """Where the model runs. "local" is a self-hosted model behind SQL_AGENT_LOCAL_MODEL_URL,
    reached through the server's Anthropic-compatible Messages endpoint (Ollama). Its id is
    also the name the server knows it by: an alias made with `ollama cp`, so the quantisation
    behind it is the server's choice and is recorded from the server, not assumed here."""

    @property
    def self_hosted(self) -> bool:
        return self.provider == "local"

    def cost(
        self, input_tokens: int, output_tokens: int, *, cache_read_tokens: int = 0, cache_write_tokens: int = 0
    ) -> float:
        """USD for one or more model calls.

        `input_tokens` is every input token, those read from or written to the prompt cache
        included, as LangChain reports it. The cached ones are priced apart: a read at the
        cache-read price, a write at 1.25 times the input price (the five-minute cache).
        """
        cached = min(input_tokens, cache_read_tokens + cache_write_tokens)
        read = min(cache_read_tokens, cached)
        written = cached - read
        read_price = self.input_price if self.cache_read_price is None else self.cache_read_price
        return (
            (input_tokens - cached) * self.input_price
            + read * read_price
            + written * self.input_price * CACHE_WRITE_MULTIPLIER
            + output_tokens * self.output_price
        ) / 1_000_000


CATALOG: tuple[ModelOption, ...] = (
    ModelOption(
        id="claude-opus-5",
        label="Opus 5",
        description="The default. Careful and thorough.",
        input_price=5.0,
        output_price=25.0,
        cache_read_price=0.50,
        evaluated="on the earlier question sets only, 23 of 23 Synthea and 14 of 14 UM at high effort (v4.2.0); not run on the current sets",
    ),
    ModelOption(
        id="claude-opus-5-5",
        label="Opus 5.5",
        description="The newest Opus, a little cheaper than Opus 5.",
        input_price=4.0,
        output_price=20.0,
        cache_read_price=0.20,
        evaluated="100% Synthea, 99.3% UM over three repeats at high effort, 7 December 2026",
    ),
    ModelOption(
        id="claude-sonnet-5-5",
        label="Sonnet 5.5",
        description="Faster and less than half the price of Opus.",
        input_price=2.0,
        output_price=10.0,
        cache_read_price=0.10,
        evaluated="97.4% Synthea, 98.7% UM over three repeats at high effort, 7 December 2026",
    ),
    ModelOption(
        id="claude-sonnet-5",
        label="Sonnet 5",
        description="The previous Sonnet, at the same price as Sonnet 5.5.",
        input_price=2.0,
        output_price=10.0,
        cache_read_price=0.20,
    ),
    ModelOption(
        id="claude-haiku-5-5",
        label="Haiku 5.5",
        description="The fastest and cheapest. Best for simple counts and lookups.",
        input_price=0.10,
        output_price=0.50,
        cache_read_price=0.01,
        evaluated="92.9% Synthea, 96.0% UM over three repeats at high effort, 7 December 2026",
    ),
    ModelOption(
        id="claude-fable-5-1",
        label="Fable 5.1",
        description="The most capable, and the slowest and most expensive. Admins only.",
        input_price=10.0,
        output_price=50.0,
        cache_read_price=0.25,
        admin_only=True,
    ),
    # Self-hosted, chosen on 7 December 2026 (Documents/local-models.md). Offered only while
    # SQL_AGENT_LOCAL_MODEL_URL is set and the server holds them. No per-token price, and the
    # server is the client's own, so a question is counted at $0 (decided 8 December 2026).
    ModelOption(
        id="qwen3.8-27b-local",
        label="Qwen3.8 27B (self-hosted)",
        description="An open-weight model on our own GPU server. Nothing leaves our servers.",
        input_price=0.0,
        output_price=0.0,
        cache_read_price=0.0,
        efforts=("high",),
        refusal_fallback=False,
        evaluated="96.2% Synthea, 96.0% UM over one repeat at 8-bit on one L40S GPU, 8 December 2026",
        provider="local",
    ),
    ModelOption(
        id="glm-4.7-flash-local",
        label="GLM-4.7-Flash (self-hosted)",
        description="A fast open-weight model on our own GPU server. Nothing leaves our servers.",
        input_price=0.0,
        output_price=0.0,
        cache_read_price=0.0,
        efforts=("high",),
        refusal_fallback=False,
        evaluated="61.5% Synthea, 80.0% UM over one repeat at 8-bit on one L40S GPU, 8 December 2026",
        provider="local",
    ),
)

_BY_ID = {option.id: option for option in CATALOG}


class ModelChoiceError(ValueError):
    """The model or effort asked for is not one this person may use."""


def find_model(model_id: str) -> ModelOption | None:
    return _BY_ID.get(model_id)


def available_models(
    *, admin: bool, local_enabled: bool = False, local_held: Collection[str] | None = None
) -> tuple[ModelOption, ...]:
    """The models this person may pick, in the order the picker shows them.

    Self-hosted models appear only while a server for them is configured, so the picker
    never offers a model that is not running. With `local_held`, the names the server says
    it holds, only those of them appear: a server that holds one model offers one.
    """
    return tuple(option for option in CATALOG if (admin or not option.admin_only) and _local_ok(option, local_enabled, local_held))


def _local_ok(option: ModelOption, local_enabled: bool, local_held: Collection[str] | None) -> bool:
    if not option.self_hosted:
        return True
    return local_enabled and (local_held is None or option.id in local_held)


def resolve_choice(
    model: str | None,
    effort: str | None,
    *,
    default_model: str,
    default_effort: str,
    admin: bool,
    local_enabled: bool = False,
    local_held: Collection[str] | None = None,
) -> tuple[ModelOption, str]:
    """The model and effort a question will run with, or ModelChoiceError.

    A missing model means the default. A missing effort means the default effort when the
    default model is used, and otherwise that model's own default. A self-hosted model is
    refused while no server for it is configured.
    """
    option = find_model(model or default_model)
    if option is None:
        raise ModelChoiceError(f"{model} is not one of the models offered here.")
    if option.admin_only and not admin:
        raise ModelChoiceError(f"{option.label} is offered to admins only.")
    if option.self_hosted and not local_enabled:
        raise ModelChoiceError(f"{option.label} runs on our own server, which is not switched on now.")
    if option.self_hosted and local_held is not None and option.id not in local_held:
        raise ModelChoiceError(f"{option.label} is not on our model server now. Pick another model.")
    if effort is None:
        effort = default_effort if option.id == default_model else option.default_effort
    if effort not in option.efforts:
        raise ModelChoiceError(f"{option.label} does not offer {effort} effort.")
    return option, effort


def estimate_cost(model_id: str, input_tokens: int, output_tokens: int) -> float | None:
    """Estimated USD, or None for a model not in the catalog."""
    option = find_model(model_id)
    return None if option is None else option.cost(input_tokens, output_tokens)


def call_cost(
    model_id: str,
    input_tokens: int,
    output_tokens: int,
    *,
    cache_read_tokens: int = 0,
    cache_write_tokens: int = 0,
) -> float:
    """USD for a model call, as it is charged to a person's usage.

    A model that is not in the catalog, such as one run locally, costs nothing here. Its
    tokens are still counted, so a limit set in tokens holds for it.
    """
    option = find_model(model_id)
    if option is None:
        return 0.0
    return option.cost(
        input_tokens, output_tokens, cache_read_tokens=cache_read_tokens, cache_write_tokens=cache_write_tokens
    )
