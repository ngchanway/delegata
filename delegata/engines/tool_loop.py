"""Provider-agnostic tool-calling types for the clone lead agent.

Workers still use BaseEngine.run() (one-shot). The clone uses complete()
so it can call tools in a loop.
"""

from dataclasses import dataclass, field
from typing import Any, Protocol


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
    stop_reason: str = "end_turn"
    # Anthropic-shaped content blocks so the next request can replay the turn.
    raw_content: list[dict[str, Any]] = field(default_factory=list)


class ToolLoopEngine(Protocol):
    async def complete(
        self,
        *,
        model: str,
        system: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        max_tokens: int = 8192,
        temperature: float | None = None,
        response_json: bool = False,
        request_timeout: float | None = None,
    ) -> AssistantTurn: ...


def anthropic_tools_to_gemini(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Convert Anthropic tool schemas to Gemini function_declarations dicts."""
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
