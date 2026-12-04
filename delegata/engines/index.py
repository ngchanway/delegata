from .base import BaseEngine
from .claude import ClaudeEngine
from .codex import CodexEngine
from .constants import canonical_engine_name
from .gemini import GeminiEngine
from .selector import (
    assess_task_complexity,
    get_available_engines,
    get_selection_summary,
    select_engine,
    smart_select_engine_and_model,
)

ENGINE_CLASSES: dict[str, type[BaseEngine]] = {
    "claude": ClaudeEngine,
    "gemini": GeminiEngine,
    "codex": CodexEngine,
}


def get_engine(engine_name: str) -> BaseEngine:
    """
    Get engine instance by name.

    Args:
        engine_name: Engine identifier (claude, gemini, codex; legacy aliases
            claude-code and antigravity are accepted)

    Returns:
        Engine instance

    Raises:
        ValueError: If the engine name is unknown

    Note: Use smart_select_engine_and_model() from selector module for
    intelligent engine/model selection based on task characteristics.
    """
    return ENGINE_CLASSES[canonical_engine_name(engine_name)]()


# Re-export selector functions for convenience
__all__ = [
    "get_engine",
    "get_available_engines",
    "select_engine",
    "smart_select_engine_and_model",
    "assess_task_complexity",
    "get_selection_summary",
]
