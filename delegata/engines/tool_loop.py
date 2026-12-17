"""Provider-agnostic tool-calling types for the clone lead agent.

Workers still use BaseEngine.run() (one-shot). The clone uses complete()
so it can call tools in a loop.
"""

from dataclasses import dataclass, field
from typing import Any, Protocol

# Anthropic ephemeral prompt-cache marker (5-minute TTL).
CACHE_CONTROL_EPHEMERAL: dict[str, str] = {"type": "ephemeral"}

SystemPrompt = str | list[dict[str, Any]]


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]


@dataclass
class AssistantTurn:
    text: str
    tool_calls: list[ToolCall] = field(default_factory=list)
    tokens_input: int = 0
    tokens_output: int = 0
    # Anthropic reports these separately from ``input_tokens`` (uncached).
    cache_creation_input_tokens: int = 0
    cache_read_input_tokens: int = 0
    stop_reason: str = "end_turn"
    # Anthropic-shaped content blocks so the next request can replay the turn.
    raw_content: list[dict[str, Any]] = field(default_factory=list)


class ToolLoopEngine(Protocol):
    async def complete(
        self,
        *,
        model: str,
        system: SystemPrompt,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        max_tokens: int = 8192,
        temperature: float | None = None,
        response_json: bool = False,
        request_timeout: float | None = None,
    ) -> AssistantTurn: ...


def flatten_system_prompt(system: SystemPrompt) -> str:
    """Join Anthropic system content blocks (or pass through a plain string)."""
    if isinstance(system, str):
        return system
    parts: list[str] = []
    for block in system:
        if not isinstance(block, dict):
            continue
        text = block.get("text")
        if isinstance(text, str) and text:
            parts.append(text)
    return "\n\n".join(parts)


def with_prompt_caching(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Copy tools and mark the last definition for Anthropic prompt caching.

    Anthropic caches a stable prefix; putting ``cache_control`` on the final
    tool definition covers the whole tools array plus earlier system blocks.
    """
    if not tools:
        return []
    copied = [dict(tool) for tool in tools]
    last = dict(copied[-1])
    last["cache_control"] = dict(CACHE_CONTROL_EPHEMERAL)
    copied[-1] = last
    return copied


def anthropic_tools_to_gemini(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Convert Anthropic tool schemas to Gemini function_declarations dicts.

    Strips Anthropic-only keys such as ``cache_control`` so Gemini adapters and
    mocks stay backwards-compatible.
    """
    decls = []
    for tool in tools:
        schema = tool.get("input_schema") or {"type": "object", "properties": {}}
        decls.append(
            {
                "name": tool["name"],
                "description": tool.get("description") or "",
                "parameters": schema,
            }
        )
    return decls
