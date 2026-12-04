"""
Smart engine and model selection based on task characteristics and API key availability.

This module provides intelligent routing to:
- Select the best available engine based on configured API keys
- Choose appropriate models based on task complexity and type
- Optimize for cost when possible
- Provide fallback options when preferred engines are unavailable
"""

import os
from collections.abc import Sequence

from ..config import get_credential
from ..engine_config import EnginePreferenceConfig, load_engine_preference_config
from ..types import TaskFile
from .constants import EngineType, canonical_engine_name
from .models import ModelTier, get_model_for_tier, resolve_model_alias


def _normalize_or_none(name: str | None) -> str | None:
    if not name:
        return None
    try:
        return canonical_engine_name(name)
    except ValueError:
        return None


# Engine availability check functions
def is_claude_available() -> bool:
    """Check if Claude is configured (Anthropic API key or Bedrock mode)."""
    # Bedrock mode can authenticate via IAM role or bearer token — no API key needed
    if os.environ.get("CLAUDE_CODE_USE_BEDROCK") == "1":
        return True
    try:
        return get_credential("ANTHROPIC_API_KEY", required=False) is not None
    except (OSError, RuntimeError):
        return False


def is_gemini_available() -> bool:
    """Check if Gemini (Antigravity) API is configured."""
    try:
        # Check both new and legacy key names
        gemini_key = get_credential("GEMINI_API_KEY", required=False)
        antigravity_key = get_credential("ANTIGRAVITY_API_KEY", required=False)
        return gemini_key is not None or antigravity_key is not None
    except (OSError, RuntimeError):
        return False


def is_openai_available() -> bool:
    """Check if OpenAI API is configured."""
    try:
        return get_credential("OPENAI_API_KEY", required=False) is not None
    except (OSError, RuntimeError):
        return False


def get_available_engines() -> list[EngineType]:
    """
    Get list of available engines based on configured API keys.

    Returns engines in preference order:
    1. Claude (best quality, streaming, retry logic)
    2. Gemini/Antigravity (good quality, fast)
    3. OpenAI/Codex (alternative)
    """
    available = []

    if is_claude_available():
        available.append("claude")

    if is_gemini_available():
        available.append("gemini")

    if is_openai_available():
        available.append("codex")

    return available


def select_engine(
    preferred_engine: str | None = None,
    task_type: str | None = None,
    runtime: str | None = None,
    config: EnginePreferenceConfig | None = None,
) -> str:
    """
    Select the best available engine.

    Args:
        preferred_engine: User's preferred engine (from agent profile)
        task_type: Type of task (code, knowledge, ops)
        runtime: Runtime environment (local, cloud)
        config: Engine preference configuration (loaded if not provided)

    Returns:
        Engine name to use

    Priority:
    1. Use preferred_engine if API key is available (agent profile override)
    2. Use configured preference order (project > user > env > default)
    3. Return first available engine as final fallback
    """
    available = get_available_engines()

    # Priority 1: Agent profile preference — only honored when actually available
    if preferred_engine:
        try:
            engine_lower = canonical_engine_name(preferred_engine)
        except ValueError:
            engine_lower = None
        if engine_lower in available:
            return engine_lower

    # Priority 2: Load configuration if not provided
    if config is None:
        config = load_engine_preference_config()

    excluded = {_normalize_or_none(e) for e in config.engine_exclude}

    # Try each engine in configured preference order (aliases normalized)
    for engine in config.engine_preference:
        engine = _normalize_or_none(engine)
        if engine in available and engine not in excluded:
            return engine

    # Final fallback: return first available (or gemini to get helpful error)
    if available:
        return available[0]
    return "gemini"


def assess_task_complexity(task: TaskFile) -> ModelTier:
    """
    Assess task complexity to choose appropriate model tier.

    Returns:
        - "flagship": Complex reasoning, architecture design, security reviews
        - "balanced": Standard development tasks, code reviews, refactoring
        - "fast": Simple tasks, documentation, straightforward implementations
        - "ultra-fast": Very simple tasks, quick queries, routine operations
    """
    title = task.frontmatter.title.lower()
    body = task.body.lower()
    task_type = task.frontmatter.type

    # Keywords indicating high complexity (flagship models)
    flagship_keywords = [
        "architecture",
        "design",
        "security",
        "audit",
        "review",
        "refactor",
        "optimize",
        "migrate",
        "scale",
        "complex",
        "distributed",
        "performance",
        "algorithm",
        "concurrent",
        "cryptography",
        "auth",
        "compliance",
        "gdpr",
        "hipaa",
    ]

    # Keywords indicating simple tasks (fast models)
    fast_keywords = [
        "fix typo",
        "update doc",
        "add comment",
        "format",
        "lint",
        "rename",
        "move file",
        "delete",
        "cleanup",
        "simple",
        "quick",
        "minor",
        "small change",
    ]

    # Check for flagship indicators
    if any(kw in title or kw in body for kw in flagship_keywords):
        return "flagship"

    # Check for fast task indicators; trivially short tasks drop to ultra-fast
    if any(kw in title or kw in body for kw in fast_keywords):
        if len(body) < 50:
            return "ultra-fast"
        return "fast"

    # Task type influences complexity
    if task_type == "ops":
        # Ops tasks require careful reasoning
        return "balanced"

    if task_type == "knowledge":
        # Research tasks benefit from better reasoning
        return "balanced"

    # Check task body length as proxy for complexity
    if len(body) > 500:
        # Longer descriptions suggest complex tasks
        return "balanced"

    if len(body) < 100:
        # Very short descriptions suggest simple tasks
        return "fast"

    # Default to balanced
    return "balanced"


def select_model_for_engine(
    engine: str,
    complexity: ModelTier,
    preferred_model: str | None = None,
    respect_preference: bool = True,
) -> str:
    """
    Select appropriate model for the given engine and task complexity.

    Now uses centralized model registry for consistent selection.

    Args:
        engine: Engine name (claude, gemini, codex)
        complexity: Task complexity tier
        preferred_model: User's preferred model (from agent profile)
        respect_preference: If False, ignore preferred_model and select based on complexity

    Returns:
        Model name (alias or full ID) appropriate for the engine
    """
    # Prefer the caller's model when set, but resolve aliases to the real ID
    # for the selected engine so run/dry-run headers match what will be called.
    if preferred_model and respect_preference:
        resolved = resolve_model_alias(preferred_model, engine=engine)
        return resolved.id if resolved else preferred_model

    # Look up model from registry — return the canonical ID, not an alias
    model_spec = get_model_for_tier(engine, complexity)

    if model_spec:
        return model_spec.id

    # Fallback to balanced tier if requested tier not found
    fallback = get_model_for_tier(engine, "balanced")
    if fallback:
        return fallback.id

    # Final fallback — generic alias resolvable by every engine
    return "composer-2"


def smart_select_engine_and_model(
    task: TaskFile,
    preferred_engine: str | None = None,
    preferred_model: str | None = None,
    runtime: str | None = None,
    respect_model_preference: bool = True,
    config: EnginePreferenceConfig | None = None,
) -> tuple[str, str]:
    """
    Smart selection of both engine and model based on task characteristics.

    Args:
        task: Task to execute
        preferred_engine: User's engine preference (from agent profile)
        preferred_model: User's model preference (from agent profile)
        runtime: Runtime environment (local, cloud)
        respect_model_preference: If False, select model based on task complexity only
        config: Engine preference configuration (loaded if not provided)

    Returns:
        Tuple of (engine_name, model_name)
    """
    # Select engine
    engine = select_engine(
        preferred_engine=preferred_engine,
        task_type=task.frontmatter.type,
        runtime=runtime,
        config=config,
    )

    # Assess task complexity
    complexity = assess_task_complexity(task)

    # Select appropriate model
    model = select_model_for_engine(
        engine=engine,
        complexity=complexity,
        preferred_model=preferred_model,
        respect_preference=respect_model_preference,
    )

    return (engine, model)


def get_selection_summary(
    engine: str, model: str, complexity: ModelTier, available_engines: Sequence[str]
) -> str:
    """
    Generate a human-readable summary of the selection.

    For logging and user feedback.
    """
    complexity_desc = {
        "flagship": "complex task requiring advanced reasoning",
        "balanced": "standard task",
        "fast": "straightforward task",
        "ultra-fast": "simple task",
    }

    available_str = ", ".join(available_engines) if available_engines else "none"

    return (
        f"Selected {engine}/{model} for {complexity_desc.get(complexity, 'task')} "
        f"(available engines: {available_str})"
    )
