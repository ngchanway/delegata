"""Single source of truth for engine names and aliases."""

from typing import Literal

ENGINES = ("claude", "gemini", "codex")

# Alternate names accepted anywhere an engine name is given.
# The deprecated 'antigravity' alias was removed — use 'gemini' (see CHANGELOG.md).
ENGINE_ALIASES = {
    "claude-code": "claude",
}

EngineType = Literal["claude", "gemini", "codex"]


def canonical_engine_name(name: str) -> str:
    """Normalize an engine name, resolving aliases. Raises on unknown engines."""
    lowered = ENGINE_ALIASES.get(name.lower(), name.lower())
    if lowered not in ENGINES:
        raise ValueError(
            f"Unknown engine '{name}'. Valid engines: {', '.join(ENGINES)}"
        )
    return lowered
