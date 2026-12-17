"""Tests for centralized model registry."""

import pytest
from delegata.engines.models import (
    MODEL_REGISTRY,
    ModelTier,
    calculate_cost,
    get_all_engines,
    get_cheapest_model,
    get_model_for_tier,
    get_models_by_engine,
    resolve_model_alias,
)


def test_registry_completeness():
    """Ensure all engines and tiers are covered."""
    engines = {"claude", "gemini", "codex"}
    tiers: set[ModelTier] = {"flagship", "balanced", "fast"}

    for engine in engines:
        for tier in tiers:
            model = get_model_for_tier(engine, tier)
            assert model is not None, f"Missing {engine}/{tier} in registry"
            assert model.engine == engine
            assert model.tier == tier
            assert not model.retired


def test_registry_size():
    """Ensure registry has expected number of models."""
    assert len(MODEL_REGISTRY) >= 18, "Registry should have at least 18 models"

    # Count by engine
    claude_count = len([m for m in MODEL_REGISTRY if m.engine == "claude"])
    gemini_count = len([m for m in MODEL_REGISTRY if m.engine == "gemini"])
    openai_count = len([m for m in MODEL_REGISTRY if m.engine == "codex"])

    assert claude_count >= 10, "Should have at least 10 Claude models"
    assert gemini_count >= 4, "Should have at least 4 Gemini models"
    assert openai_count >= 3, "Should have at least 3 OpenAI models"


def test_get_model_for_tier_claude():
    """Test tier-based model lookup for Claude."""
    claude_opus = get_model_for_tier("claude", "flagship")
    assert claude_opus is not None
    assert claude_opus.id == "claude-opus-5-5"
    assert "opus" in claude_opus.aliases

    claude_sonnet = get_model_for_tier("claude", "balanced")
    assert claude_sonnet is not None
    assert claude_sonnet.id == "claude-sonnet-5-5"
    assert "sonnet" in claude_sonnet.aliases

    claude_haiku = get_model_for_tier("claude", "fast")
    assert claude_haiku is not None
    assert claude_haiku.id == "claude-haiku-5-5"
    assert "haiku" in claude_haiku.aliases


def test_get_model_for_tier_gemini():
    """Test tier-based model lookup for Gemini."""
    gemini_pro = get_model_for_tier("gemini", "flagship")
    assert gemini_pro is not None
    assert gemini_pro.id == "gemini-4-hydrogen"

    gemini_flash = get_model_for_tier("gemini", "balanced")
    assert gemini_flash is not None
    assert gemini_flash.id == "gemini-3.8-flash"


def test_get_model_for_tier_openai():
    """Test tier-based model lookup for OpenAI."""
    gpt_flagship = get_model_for_tier("codex", "flagship")
    assert gpt_flagship is not None
    assert gpt_flagship.id == "gpt-6.2-sol"

    gpt_balanced = get_model_for_tier("codex", "balanced")
    assert gpt_balanced is not None
    assert gpt_balanced.id == "gpt-6.1-terra"

    gpt_fast = get_model_for_tier("codex", "fast")
    assert gpt_fast is not None
    assert gpt_fast.id == "gpt-6-luna"


def test_resolve_model_alias_by_alias():
    """Test alias resolution for common aliases."""
    # Claude opus
    opus = resolve_model_alias("opus", engine="claude")
    assert opus is not None
    assert opus.id == "claude-opus-5-5"
    assert opus.engine == "claude"

    # Claude sonnet
    sonnet = resolve_model_alias("sonnet", engine="claude")
    assert sonnet is not None
    assert sonnet.id == "claude-sonnet-5-5"

    # Claude haiku
    haiku = resolve_model_alias("haiku", engine="claude")
    assert haiku is not None
    assert haiku.id == "claude-haiku-5-5"


def test_resolve_model_alias_by_id():
    """Test alias resolution using full model ID."""
    sonnet = resolve_model_alias("claude-sonnet-5-5")
    assert sonnet is not None
    assert sonnet.id == "claude-sonnet-5-5"

    opus = resolve_model_alias("claude-opus-5-5")
    assert opus is not None
    assert opus.id == "claude-opus-5-5"

    # Retired IDs still resolve for costing old logs
    old = resolve_model_alias("claude-opus-4-8")
    assert old is not None
    assert old.retired is True


def test_resolve_model_alias_composer2():
    """Test cross-engine composer-2 alias."""
    # composer-2 maps to different models per engine
    claude_composer = resolve_model_alias("composer-2", engine="claude")
    assert claude_composer is not None
    assert claude_composer.engine == "claude"
    assert claude_composer.id == "claude-sonnet-5-5"

    gemini_composer = resolve_model_alias("composer-2", engine="gemini")
    assert gemini_composer is not None
    assert gemini_composer.engine == "gemini"
    assert gemini_composer.id == "gemini-3.8-flash"

    openai_composer = resolve_model_alias("composer-2", engine="codex")
    assert openai_composer is not None
    assert openai_composer.engine == "codex"
    assert openai_composer.id == "gpt-6.1-terra"


def test_gemini_sonnet_resolves_to_balanced_tier():
    """Gemini sonnet alias must map to the balanced Flash tier (not shut-down 2.5)."""
    sonnet = resolve_model_alias("sonnet", engine="gemini")
    assert sonnet is not None
    assert sonnet.id == "gemini-3.8-flash"
    assert sonnet.tier == "balanced"
    assert not sonnet.retired


def test_aliases_never_resolve_to_retired_models():
    """No alias on any engine may select a retired model."""
    for model in MODEL_REGISTRY:
        if model.retired:
            assert model.aliases == [], f"retired {model.id} still has aliases"
    for engine in get_all_engines():
        for alias in ("opus", "sonnet", "haiku", "composer-2"):
            resolved = resolve_model_alias(alias, engine=engine)
            assert resolved is not None, f"{engine}/{alias} unresolved"
            assert not resolved.retired, f"{engine}/{alias} -> retired {resolved.id}"


def test_resolve_model_alias_not_found():
    """Test alias resolution returns None for unknown aliases."""
    unknown = resolve_model_alias("nonexistent-model")
    assert unknown is None


def test_calculate_cost_claude_opus():
    """Test cost calculation for Claude Opus 5.5."""
    cost = calculate_cost("claude-opus-5-5", 100_000, 50_000)
    expected = (100_000 / 1_000_000) * 4.0 + (50_000 / 1_000_000) * 20.0
    assert cost == pytest.approx(expected, abs=0.000001)
    assert cost == pytest.approx(1.4, abs=0.01)


def test_calculate_cost_claude_sonnet():
    """Test cost calculation for Claude Sonnet 5.5."""
    cost = calculate_cost("claude-sonnet-5-5", 100_000, 50_000)
    expected = (100_000 / 1_000_000) * 2.0 + (50_000 / 1_000_000) * 10.0
    assert cost == pytest.approx(expected, abs=0.000001)
    assert cost == pytest.approx(0.7, abs=0.01)


def test_calculate_cost_with_cache_tokens_no_double_count():
    """Cache write/read use multipliers; uncached input is billed once."""
    from delegata.engines.models import (
        CACHE_CREATION_MULTIPLIER,
        CACHE_READ_MULTIPLIER,
    )

    # Sonnet: $2 / MTok input, $10 / MTok output
    cost = calculate_cost(
        "claude-sonnet-5-5",
        100_000,  # uncached
        10_000,
        cache_creation_input_tokens=40_000,
        cache_read_input_tokens=20_000,
    )
    expected = (
        (100_000 / 1_000_000) * 2.0
        + (40_000 / 1_000_000) * 2.0 * CACHE_CREATION_MULTIPLIER
        + (20_000 / 1_000_000) * 2.0 * CACHE_READ_MULTIPLIER
        + (10_000 / 1_000_000) * 10.0
    )
    assert cost == pytest.approx(expected, abs=0.000001)
    # Without cache kwargs, cost must match the pre-caching formula.
    baseline = calculate_cost("claude-sonnet-5-5", 100_000, 10_000)
    assert baseline == pytest.approx(0.3, abs=0.000001)
    assert cost > baseline


def test_calculate_cost_defaults_missing_cache_to_zero():
    cost = calculate_cost("claude-sonnet-5-5", 1_000, 0)
    assert cost == calculate_cost(
        "claude-sonnet-5-5",
        1_000,
        0,
        cache_creation_input_tokens=0,
        cache_read_input_tokens=0,
    )


def test_calculate_cost_gemini_flash():
    """Test cost calculation for Gemini 3.8 Flash (standard post-promo price)."""
    cost = calculate_cost("gemini-3.8-flash", 100_000, 50_000)
    expected = (100_000 / 1_000_000) * 1.50 + (50_000 / 1_000_000) * 7.50
    assert cost == pytest.approx(expected, abs=0.000001)


def test_calculate_cost_respects_engine_for_aliases():
    """composer-2 without engine → Claude; with engine=gemini → Gemini rates."""
    claude_cost = calculate_cost("composer-2", 100_000, 50_000)
    gemini_cost = calculate_cost("composer-2", 100_000, 50_000, engine="gemini")
    pinned = calculate_cost("gemini-3.1-flash-lite", 100_000, 50_000, engine="gemini")
    assert claude_cost != gemini_cost
    assert pinned == pytest.approx(0.1, abs=0.000001)


def test_calculate_cost_retired_model():
    """Retired model IDs remain costable for old run logs."""
    cost = calculate_cost("claude-opus-4-8", 100_000, 50_000)
    expected = (100_000 / 1_000_000) * 5.0 + (50_000 / 1_000_000) * 25.0
    assert cost == pytest.approx(expected, abs=0.000001)


def test_calculate_cost_unknown_model():
    """Test cost calculation fallback for unknown model."""
    # Should use default pricing: $3 input, $15 output
    cost = calculate_cost("unknown-model", 100_000, 50_000)
    expected = (100_000 / 1_000_000) * 3.0 + (50_000 / 1_000_000) * 15.0
    assert cost == pytest.approx(expected, abs=0.000001)


def test_get_models_by_engine():
    """Test engine filtering."""
    claude_models = get_models_by_engine("claude")
    assert len(claude_models) >= 10
    assert all(m.engine == "claude" for m in claude_models)

    gemini_models = get_models_by_engine("gemini")
    assert len(gemini_models) >= 4
    assert all(m.engine == "gemini" for m in gemini_models)

    openai_models = get_models_by_engine("codex")
    assert len(openai_models) >= 3
    assert all(m.engine == "codex" for m in openai_models)


def test_get_all_engines():
    """Test getting list of all engines."""
    engines = get_all_engines()
    assert engines == ["claude", "codex", "gemini"]


def test_get_cheapest_model():
    """Test finding cheapest model overall."""
    cheapest = get_cheapest_model()
    assert cheapest is not None
    assert not cheapest.retired
    # Haiku-class models at $0.10/$0.50 win the weighted 40/60 score
    assert cheapest.id in ["claude-haiku-5-5", "gpt-6-luna"]


def test_get_cheapest_model_by_tier():
    """Test finding cheapest model per tier."""
    cheapest_flagship = get_cheapest_model(tier="flagship")
    assert cheapest_flagship is not None
    assert cheapest_flagship.tier == "flagship"
    assert cheapest_flagship.engine == "gemini"
    assert cheapest_flagship.id == "gemini-4-hydrogen"

    cheapest_balanced = get_cheapest_model(tier="balanced")
    assert cheapest_balanced is not None
    assert cheapest_balanced.tier == "balanced"

    cheapest_fast = get_cheapest_model(tier="fast")
    assert cheapest_fast is not None
    assert cheapest_fast.tier == "fast"


def test_bedrock_ids_present():
    """Test Bedrock model IDs are present for Claude models."""
    claude_models = get_models_by_engine("claude")
    for model in claude_models:
        assert model.bedrock_id is not None, f"{model.id} missing Bedrock ID"
        # Bedrock IDs should contain "anthropic" or "us.anthropic"
        assert "anthropic" in model.bedrock_id.lower()


def test_model_spec_immutable():
    """Test that ModelSpec is frozen (immutable)."""
    opus = get_model_for_tier("claude", "flagship")
    assert opus is not None

    # Should raise an error when trying to modify
    with pytest.raises(Exception):  # FrozenInstanceError in dataclasses
        opus.pricing_input = 999.0  # pyright: ignore[reportAttributeAccessIssue]  # deliberate write to a frozen dataclass


def test_pricing_positive():
    """Ensure all models have positive pricing."""
    for model in MODEL_REGISTRY:
        assert model.pricing_input > 0, f"{model.id} has invalid input pricing"
        assert model.pricing_output > 0, f"{model.id} has invalid output pricing"
        assert model.pricing_output >= model.pricing_input, (
            f"{model.id} output pricing should be >= input pricing"
        )


def test_all_models_have_engine():
    """Ensure all models belong to a valid engine."""
    valid_engines = {"claude", "gemini", "codex"}
    for model in MODEL_REGISTRY:
        assert model.engine in valid_engines, (
            f"{model.id} has invalid engine: {model.engine}"
        )


def test_all_models_have_tier():
    """Ensure all models have a valid tier."""
    valid_tiers = {"flagship", "balanced", "fast", "ultra-fast"}
    for model in MODEL_REGISTRY:
        assert model.tier in valid_tiers, f"{model.id} has invalid tier: {model.tier}"
