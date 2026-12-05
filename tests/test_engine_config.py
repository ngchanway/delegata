"""Tests for engine preference configuration system."""

from unittest.mock import patch

import pytest
from delegata.engine_config import (
    EnginePreferenceConfig,
    calculate_weighted_cost,
    get_cost_based_engine_order,
    get_engine_default_cost,
    load_engine_preference_config,
    validate_engine_list,
)


def test_calculate_weighted_cost():
    """Test weighted cost calculation."""
    # 40/60 split (default)
    cost = calculate_weighted_cost(1.0, 2.0, 0.4, 0.6)
    assert cost == pytest.approx(1.6)

    # 50/50 split
    cost = calculate_weighted_cost(1.0, 2.0, 0.5, 0.5)
    assert cost == pytest.approx(1.5)

    # Real pricing: Gemini 3.5 Flash-Lite
    cost = calculate_weighted_cost(0.30, 2.50, 0.4, 0.6)
    assert cost == pytest.approx(1.62, abs=0.01)


def test_get_cost_based_engine_order():
    """Test cost-based ordering returns cheapest first."""
    order = get_cost_based_engine_order()

    # Should return all 3 engines
    assert len(order) == 3
    assert set(order) == {"claude", "gemini", "codex"}

    # Should be sorted by cost (cheapest first)
    costs = [get_engine_default_cost(e) for e in order]
    assert costs == sorted(costs)

    # Balanced-tier defaults: codex (gpt-6.1-terra) is cheapest, then gemini, then claude
    assert order[0] == "codex"
    assert order == ["codex", "gemini", "claude"]


def test_get_engine_default_cost():
    """Test engine cost calculation from registry (balanced-tier defaults)."""
    # Gemini balanced: gemini-3.8-flash at standard $1.50/$7.50
    gemini_cost = get_engine_default_cost("gemini")
    assert gemini_cost == pytest.approx(0.4 * 1.50 + 0.6 * 7.50, abs=0.01)

    # Claude balanced: claude-sonnet-5-5 at $2/$10
    claude_cost = get_engine_default_cost("claude")
    assert claude_cost == pytest.approx(0.4 * 2.0 + 0.6 * 10.0, abs=0.01)

    # Codex balanced: gpt-6.1-terra at $1/$5
    codex_cost = get_engine_default_cost("codex")
    assert codex_cost == pytest.approx(0.4 * 1.0 + 0.6 * 5.0, abs=0.01)

    # Cost-based order uses balanced defaults: codex < gemini? Wait:
    # terra 0.4*1+0.6*5 = 3.4; gemini 0.4*1.5+0.6*7.5 = 5.1; claude 0.4*2+0.6*10 = 6.8
    assert codex_cost < gemini_cost < claude_cost


def test_validate_engine_list():
    """Test engine name validation."""
    # Valid engines
    valid, error = validate_engine_list(["claude", "gemini", "codex"])
    assert valid is True
    assert error is None

    # Single valid engine
    valid, error = validate_engine_list(["gemini"])
    assert valid is True

    # Invalid engine
    valid, error = validate_engine_list(["claude", "invalid"])
    assert valid is False
    assert error is not None
    assert "invalid" in error.lower()

    # Multiple invalid
    valid, error = validate_engine_list(["bad1", "bad2"])
    assert valid is False


def test_load_default_config():
    """Test default config when no files exist."""
    with patch("delegata.engine_config.load_project_config", return_value=None):
        with patch("delegata.engine_config.load_user_config", return_value=None):
            with patch("delegata.engine_config.load_env_config", return_value=None):
                config = load_engine_preference_config()

                assert config.source == "default"
                assert config.ordering_strategy == "auto-cost"
                assert config.engine_preference == get_cost_based_engine_order()
                assert config.engine_exclude == []
                assert config.cost_optimization == {"input_output_ratio": [40, 60]}


def test_load_project_config():
    """Test project config takes precedence."""
    project_config = {
        "engine_preference": ["claude", "gemini"],
        "engine_exclude": ["codex"],
        "ordering_strategy": "explicit",
    }

    with patch(
        "delegata.engine_config.load_project_config", return_value=project_config
    ):
        config = load_engine_preference_config()

        assert config.source == "project"
        assert config.engine_preference == ["claude", "gemini"]
        assert config.engine_exclude == ["codex"]
        assert config.ordering_strategy == "explicit"


def test_load_user_config():
    """Test user config when no project config."""
    user_config = {
        "engine_preference": ["gemini", "claude", "codex"],
        "engine_exclude": [],
        "ordering_strategy": "explicit",
    }

    with patch("delegata.engine_config.load_project_config", return_value=None):
        with patch("delegata.engine_config.load_user_config", return_value=user_config):
            config = load_engine_preference_config()

            assert config.source == "user"
            assert config.engine_preference == ["gemini", "claude", "codex"]
            assert config.engine_exclude == []


def test_auto_cost_strategy():
    """Test auto-cost strategy resolves to cost-based order."""
    config_data = {
        "engine_preference": "auto-cost",
        "engine_exclude": [],
        "ordering_strategy": "auto-cost",
    }

    with patch("delegata.engine_config.load_project_config", return_value=config_data):
        config = load_engine_preference_config()

        assert config.engine_preference == get_cost_based_engine_order()
        assert config.ordering_strategy == "auto-cost"


def test_env_config():
    """Test environment variable configuration."""
    env_config = {
        "engine_preference": ["codex", "gemini"],
        "engine_exclude": ["claude"],
    }

    with patch("delegata.engine_config.load_project_config", return_value=None):
        with patch("delegata.engine_config.load_user_config", return_value=None):
            with patch(
                "delegata.engine_config.load_env_config", return_value=env_config
            ):
                config = load_engine_preference_config()

                assert config.source == "env"
                assert config.engine_preference == ["codex", "gemini"]
                assert config.engine_exclude == ["claude"]


def test_engine_exclusion_with_selector():
    """Test engine exclusion filtering with selector."""
    from delegata.engines.selector import select_engine

    config = EnginePreferenceConfig(
        engine_preference=["claude", "gemini", "codex"],
        engine_exclude=["claude"],
        ordering_strategy="explicit",
        cost_optimization={},
        source="default",
    )

    # Mock all engines available
    with patch(
        "delegata.engines.selector.get_available_engines",
        return_value=["claude", "gemini", "codex"],
    ):
        engine = select_engine(config=config)

        # Should skip claude (excluded) and use gemini
        assert engine == "gemini"


def test_preference_order_respected():
    """Test that explicit preference order is respected."""
    from delegata.engines.selector import select_engine

    # Custom order: codex first
    config = EnginePreferenceConfig(
        engine_preference=["codex", "gemini", "claude"],
        engine_exclude=[],
        ordering_strategy="explicit",
        cost_optimization={},
        source="default",
    )

    with patch(
        "delegata.engines.selector.get_available_engines",
        return_value=["claude", "gemini", "codex"],
    ):
        engine = select_engine(config=config)
        assert engine == "codex"  # First in preference list


def test_agent_profile_overrides_config():
    """Test agent profile engine preference overrides configuration."""
    from delegata.engines.selector import select_engine

    config = EnginePreferenceConfig(
        engine_preference=["codex", "gemini"],
        engine_exclude=[],
        ordering_strategy="explicit",
        cost_optimization={},
        source="default",
    )

    with patch(
        "delegata.engines.selector.get_available_engines",
        return_value=["claude", "gemini", "codex"],
    ):
        # Agent specifies claude
        engine = select_engine(preferred_engine="claude", config=config)
        assert engine == "claude"  # Agent preference wins


def test_fallback_when_preferences_unavailable():
    """Test fallback when preferred engines are not available."""
    from delegata.engines.selector import select_engine

    config = EnginePreferenceConfig(
        engine_preference=["claude", "codex"],  # Neither available
        engine_exclude=[],
        ordering_strategy="explicit",
        cost_optimization={},
        source="default",
    )

    # Only gemini available
    with patch(
        "delegata.engines.selector.get_available_engines", return_value=["gemini"]
    ):
        engine = select_engine(config=config)
        # Should fallback to available engine
        assert engine == "gemini"


def test_config_precedence_order():
    """Test configuration precedence: project > user > env > default."""
    project_cfg = {"engine_preference": ["claude"]}
    user_cfg = {"engine_preference": ["codex"]}
    env_cfg = {"engine_preference": ["gemini"]}

    # Project wins
    with patch("delegata.engine_config.load_project_config", return_value=project_cfg):
        with patch("delegata.engine_config.load_user_config", return_value=user_cfg):
            with patch("delegata.engine_config.load_env_config", return_value=env_cfg):
                config = load_engine_preference_config()
                assert config.source == "project"
                assert config.engine_preference == ["claude"]

    # User wins when no project
    with patch("delegata.engine_config.load_project_config", return_value=None):
        with patch("delegata.engine_config.load_user_config", return_value=user_cfg):
            with patch("delegata.engine_config.load_env_config", return_value=env_cfg):
                config = load_engine_preference_config()
                assert config.source == "user"
                assert config.engine_preference == ["codex"]

    # Env wins when no project/user
    with patch("delegata.engine_config.load_project_config", return_value=None):
        with patch("delegata.engine_config.load_user_config", return_value=None):
            with patch("delegata.engine_config.load_env_config", return_value=env_cfg):
                config = load_engine_preference_config()
                assert config.source == "env"
                assert config.engine_preference == ["gemini"]
