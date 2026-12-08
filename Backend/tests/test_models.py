import pytest

from sql_agent.config import DEFAULT_EFFORT, DEFAULT_MODEL
from sql_agent.models import (
    CATALOG,
    VALID_EFFORTS,
    ModelChoiceError,
    available_models,
    estimate_cost,
    find_model,
    resolve_choice,
)


def _resolve(model=None, effort=None, *, admin=False):
    return resolve_choice(model, effort, default_model=DEFAULT_MODEL, default_effort=DEFAULT_EFFORT, admin=admin)


def test_the_catalog_is_well_formed():
    ids = [option.id for option in CATALOG]
    assert len(ids) == len(set(ids))
    assert CATALOG[0].id == DEFAULT_MODEL, "the default comes first in the picker"
    for option in CATALOG:
        assert option.efforts and set(option.efforts) <= set(VALID_EFFORTS)
        assert option.default_effort in option.efforts
        if option.self_hosted:
            continue  # checked in the next test
        assert option.input_price > 0 and option.output_price > option.input_price
        assert option.id.startswith("claude-") and not option.id[-8:].isdigit(), "no dated snapshot ids"


def test_self_hosted_models_are_free_per_token_and_never_take_anthropic_only_features():
    local = [option for option in CATALOG if option.self_hosted]
    assert [option.id for option in local] == ["qwen3.8-27b-local", "glm-4.7-flash-local"]
    for option in local:
        assert option.provider == "local" and option.self_hosted
        assert (option.input_price, option.output_price, option.cache_read_price) == (0, 0, 0)
        assert option.refusal_fallback is False and option.efforts == ("high",)
        assert option.evaluated and "8 December 2026" in option.evaluated, "measured, so the picker shows it"
        assert "/" not in option.id and ":" not in option.id, "the id names a folder of the evaluation archive"
    assert all(not option.self_hosted for option in CATALOG if option.id.startswith("claude-"))


def test_self_hosted_models_are_offered_only_while_their_server_is_set():
    off = {option.id for option in available_models(admin=True)}
    on = {option.id for option in available_models(admin=False, local_enabled=True)}
    assert "qwen3.8-27b-local" not in off and "glm-4.7-flash-local" not in off
    assert {"qwen3.8-27b-local", "glm-4.7-flash-local"} <= on, "offered to everyone, not only admins"
    with pytest.raises(ModelChoiceError, match="not switched on"):
        _resolve("qwen3.8-27b-local", "high", admin=True)
    option, effort = resolve_choice(
        "glm-4.7-flash-local", None, default_model=DEFAULT_MODEL, default_effort=DEFAULT_EFFORT, admin=False, local_enabled=True
    )
    assert (option.id, effort) == ("glm-4.7-flash-local", "high")
    with pytest.raises(ModelChoiceError, match="does not offer low"):
        resolve_choice(
            "glm-4.7-flash-local", "low", default_model=DEFAULT_MODEL, default_effort=DEFAULT_EFFORT, admin=False, local_enabled=True
        )


def test_nothing_chosen_means_the_default_model_at_the_configured_effort():
    option, effort = _resolve()
    assert (option.id, effort) == (DEFAULT_MODEL, DEFAULT_EFFORT)


def test_a_choice_is_kept_and_a_missing_effort_takes_the_model_s_own_default():
    assert _resolve("claude-haiku-5-5", "low")[1] == "low"
    option, effort = _resolve("claude-sonnet-5-5")
    assert option.id == "claude-sonnet-5-5" and effort == option.default_effort


@pytest.mark.parametrize("model,effort", [("claude-2", None), ("", "high"), ("claude-opus-5", "extreme")])
def test_anything_not_offered_is_refused(model, effort):
    with pytest.raises(ModelChoiceError):
        _resolve(model or "nope", effort)


def test_admin_only_models_are_hidden_and_refused_for_everyone_else():
    fable = find_model("claude-fable-5-1")
    assert fable is not None and fable.admin_only
    assert fable not in available_models(admin=False)
    assert fable in available_models(admin=True)
    with pytest.raises(ModelChoiceError, match="admins only"):
        _resolve("claude-fable-5-1")
    assert _resolve("claude-fable-5-1", admin=True)[0] is fable


def test_cost_is_estimated_at_the_base_price():
    assert estimate_cost("claude-opus-5", 1_000_000, 100_000) == pytest.approx(5.0 + 2.5)
    assert estimate_cost("claude-haiku-5-5", 30_000, 1_000) == pytest.approx(0.0035)
    assert estimate_cost("claude-2", 1, 1) is None


def test_a_self_hosted_model_the_server_does_not_hold_is_neither_offered_nor_accepted():
    from sql_agent.models import ModelChoiceError, available_models, resolve_choice

    ids = [option.id for option in available_models(admin=False, local_enabled=True, local_held={"glm-4.7-flash-local"})]
    assert "glm-4.7-flash-local" in ids and "qwen3.8-27b-local" not in ids and "claude-opus-5" in ids
    assert {"glm-4.7-flash-local", "qwen3.8-27b-local"} <= {option.id for option in available_models(admin=False, local_enabled=True)}
    with pytest.raises(ModelChoiceError, match="not on our model server now"):
        resolve_choice("qwen3.8-27b-local", "high", default_model="claude-opus-5", default_effort="high", admin=False, local_enabled=True, local_held=frozenset())
