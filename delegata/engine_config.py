"""
Engine preference configuration system.

Supports multi-level configuration:
- Project: .delegata/engine-prefs.json
- User: $DELEGATA_HOME/engine-prefs.json (default ~/.delegata)
- Environment: DELEGATA_ENGINE_PREFERENCE
- Default: Cost-based ordering

This module uses the centralized model registry to calculate accurate costs.
"""

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from .engines.constants import ENGINES, canonical_engine_name
from .engines.models import get_models_by_engine
from .paths import PATHS


@dataclass
class EnginePreferenceConfig:
    """Engine preference configuration."""

    engine_preference: list[str]
    engine_exclude: list[str]
    ordering_strategy: Literal["explicit", "auto-cost"]
    cost_optimization: dict[str, Any]
    source: Literal["agent", "project", "user", "env", "default"]


def calculate_weighted_cost(
    input_cost: float,
    output_cost: float,
    input_ratio: float = 0.4,
    output_ratio: float = 0.6,
) -> float:
    """
    Calculate weighted cost per million tokens.

    Default 40/60 split reflects typical agentic workloads
    (more output than input due to generation).
    """
    return (input_ratio * input_cost) + (output_ratio * output_cost)


def get_engine_default_cost(engine: str) -> float:
    """
    Get typical cost for engine's balanced-tier model.

    Uses centralized model registry for accurate pricing.
    """
    from .engines.models import get_model_for_tier

    # Get balanced tier model (most common use case)
    model = get_model_for_tier(engine, "balanced")

    if not model:
        # Fallback to any model from this engine
        models = get_models_by_engine(engine)
        if models:
            model = models[0]
        else:
            return 999.99  # Unknown engine, sort last

    return calculate_weighted_cost(model.pricing_input, model.pricing_output)


def get_cost_based_engine_order() -> list[str]:
    """
    Calculate cost-based engine ordering (cheapest first).

    Uses centralized model registry for accurate pricing.
    """
    return sorted(ENGINES, key=get_engine_default_cost)


def project_config_path() -> Path:
    return Path.cwd() / ".delegata" / "engine-prefs.json"


def user_config_path() -> Path:
    return PATHS.home / "engine-prefs.json"


def _load_json_config(config_path: Path) -> dict[str, Any] | None:
    if config_path.exists():
        try:
            return json.loads(config_path.read_text())
        except Exception:
            return None
    return None


def load_project_config() -> dict[str, Any] | None:
    """Load project-level config from .delegata/engine-prefs.json"""
    return _load_json_config(project_config_path())


def load_user_config() -> dict[str, Any] | None:
    """Load user-level config from ``$DELEGATA_HOME/engine-prefs.json``."""
    return _load_json_config(user_config_path())


def save_engine_preference_config(
    config_data: dict[str, Any], scope: Literal["project", "user"] = "user"
) -> Path:
    """Persist engine preference config; returns the path written."""
    config_path = project_config_path() if scope == "project" else user_config_path()
    config_path.parent.mkdir(parents=True, exist_ok=True)
    config_path.write_text(json.dumps(config_data, indent=2))
    return config_path


def delete_engine_preference_config(
    scope: Literal["project", "user"],
) -> Path | None:
    """Remove a saved engine preference config; returns the removed path if it existed."""
    config_path = project_config_path() if scope == "project" else user_config_path()
    if config_path.exists():
        config_path.unlink()
        return config_path
    return None


def load_env_config() -> dict[str, Any] | None:
    """Load config from environment variables."""
    pref = os.getenv("DELEGATA_ENGINE_PREFERENCE")
    exclude = os.getenv("DELEGATA_ENGINE_EXCLUDE")

    if pref or exclude:
        return {
            "engine_preference": pref.split(",") if pref else None,
            "engine_exclude": exclude.split(",") if exclude else [],
        }
    return None


def validate_engine_list(engines: list[str]) -> tuple[bool, str | None]:
    """Validate engine names (aliases like 'antigravity' are accepted)."""
    invalid = []
    for e in engines:
        try:
            canonical_engine_name(e)
        except ValueError:
            invalid.append(e)
    if invalid:
        return False, f"Invalid engine names: {', '.join(invalid)}"
    return True, None


def load_engine_preference_config() -> EnginePreferenceConfig:
    """
    Load engine preferences with precedence:
    project > user > env > default

    Returns EnginePreferenceConfig with source attribution.
    """
    # Try project config
    config = load_project_config()
    if config:
        pref = config.get("engine_preference")
        if pref == "auto-cost":
            pref = get_cost_based_engine_order()
        return EnginePreferenceConfig(
            engine_preference=pref or get_cost_based_engine_order(),
            engine_exclude=config.get("engine_exclude", []),
            ordering_strategy=config.get("ordering_strategy", "explicit"),
            cost_optimization=config.get("cost_optimization", {}),
            source="project",
        )

    # Try user config
    config = load_user_config()
    if config:
        pref = config.get("engine_preference")
        if pref == "auto-cost":
            pref = get_cost_based_engine_order()
        return EnginePreferenceConfig(
            engine_preference=pref or get_cost_based_engine_order(),
            engine_exclude=config.get("engine_exclude", []),
            ordering_strategy=config.get("ordering_strategy", "explicit"),
            cost_optimization=config.get("cost_optimization", {}),
            source="user",
        )

    # Try environment
    config = load_env_config()
    if config:
        pref = config.get("engine_preference")
        return EnginePreferenceConfig(
            engine_preference=pref or get_cost_based_engine_order(),
            engine_exclude=config.get("engine_exclude", []),
            ordering_strategy="explicit" if pref else "auto-cost",
            cost_optimization={},
            source="env",
        )

    # Default: cost-based ordering
    return EnginePreferenceConfig(
        engine_preference=get_cost_based_engine_order(),
        engine_exclude=[],
        ordering_strategy="auto-cost",
        cost_optimization={"input_output_ratio": [40, 60]},
        source="default",
    )
