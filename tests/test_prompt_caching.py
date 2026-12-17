"""Anthropic prompt caching: system blocks, tools, and Claude request shape."""

from unittest.mock import Mock, patch

import pytest
from delegata.clone import (
    build_dynamic_system_prompt,
    build_stable_system_prompt,
    build_system_prompt,
    build_system_prompt_blocks,
    system_prompt_for_engine,
    tools_for_engine,
)
from delegata.clone_tools import TOOLS
from delegata.engines.claude import ClaudeEngine
from delegata.engines.tool_loop import (
    CACHE_CONTROL_EPHEMERAL,
    anthropic_tools_to_gemini,
    flatten_system_prompt,
    with_prompt_caching,
)


def test_system_prompt_splits_stable_and_dynamic(tmp_paths):
    stable = build_stable_system_prompt()
    dynamic = build_dynamic_system_prompt()
    full = build_system_prompt()
    assert "Depth 1" in stable
    assert "Never send email" in stable
    assert "## Memory" not in stable
    assert "## Queue" in dynamic
    assert stable.rstrip() in full
    assert dynamic in full


def test_system_prompt_blocks_cache_stable_prefix_only(tmp_paths):
    blocks = build_system_prompt_blocks()
    assert len(blocks) == 2
    assert blocks[0]["type"] == "text"
    assert blocks[0]["cache_control"] == CACHE_CONTROL_EPHEMERAL
    assert "Depth 1" in blocks[0]["text"]
    assert "cache_control" not in blocks[1]
    assert "## Queue" in blocks[1]["text"]


def test_system_prompt_for_engine_claude_vs_gemini(tmp_paths):
    claude = system_prompt_for_engine("claude")
    gemini = system_prompt_for_engine("gemini")
    assert isinstance(claude, list)
    assert isinstance(gemini, str)
    flat = flatten_system_prompt(claude)
    assert "Depth 1" in flat
    assert "Depth 1" in gemini
    assert "## Queue" in flat
    assert "## Queue" in gemini


def test_tools_for_engine_adds_cache_control_on_last_tool():
    plain = tools_for_engine("gemini")
    cached = tools_for_engine("claude")
    assert plain is TOOLS or plain == TOOLS
    assert "cache_control" not in plain[-1]
    assert cached[-1]["cache_control"] == CACHE_CONTROL_EPHEMERAL
    # Original TOOLS must stay unmodified for Gemini/mocks.
    assert "cache_control" not in TOOLS[-1]


def test_with_prompt_caching_does_not_mutate_source():
    original = [{"name": "a", "input_schema": {}}, {"name": "b", "input_schema": {}}]
    cached = with_prompt_caching(original)
    assert "cache_control" not in original[-1]
    assert cached[-1]["cache_control"] == {"type": "ephemeral"}
    assert cached[0] is not original[0]


def test_gemini_tool_conversion_strips_cache_control():
    tools = with_prompt_caching(TOOLS)
    decls = anthropic_tools_to_gemini(tools)
    assert all("cache_control" not in d for d in decls)
    assert decls[0]["name"] == TOOLS[0]["name"]


@pytest.mark.asyncio
async def test_claude_complete_passes_system_blocks_and_cache_tokens(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    engine = ClaudeEngine()

    text_block = Mock()
    text_block.type = "text"
    text_block.text = "ok"
    response = Mock()
    response.content = [text_block]
    response.usage = Mock(
        input_tokens=12,
        output_tokens=3,
        cache_creation_input_tokens=100,
        cache_read_input_tokens=50,
    )
    response.stop_reason = "end_turn"

    system_blocks = build_system_prompt_blocks()
    tools = with_prompt_caching(
        [{"name": "list_tasks", "input_schema": {"type": "object"}}]
    )

    with patch("delegata.engines.claude.Anthropic") as mock_anthropic:
        client = Mock()
        client.messages.create.return_value = response
        mock_anthropic.return_value = client
        turn = await engine.complete(
            model="sonnet",
            system=system_blocks,
            messages=[{"role": "user", "content": "hi"}],
            tools=tools,
        )

    kwargs = client.messages.create.call_args.kwargs
    assert kwargs["system"] == system_blocks
    assert kwargs["tools"][-1]["cache_control"] == {"type": "ephemeral"}
    assert turn.tokens_input == 12
    assert turn.tokens_output == 3
    assert turn.cache_creation_input_tokens == 100
    assert turn.cache_read_input_tokens == 50


@pytest.mark.asyncio
async def test_claude_complete_defaults_missing_cache_fields(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    engine = ClaudeEngine()
    text_block = Mock()
    text_block.type = "text"
    text_block.text = "ok"
    response = Mock()
    response.content = [text_block]
    # Older SDK mocks may omit cache fields entirely.
    response.usage = Mock(spec=["input_tokens", "output_tokens"])
    response.usage.input_tokens = 1
    response.usage.output_tokens = 2
    response.stop_reason = "end_turn"

    with patch("delegata.engines.claude.Anthropic") as mock_anthropic:
        client = Mock()
        client.messages.create.return_value = response
        mock_anthropic.return_value = client
        turn = await engine.complete(
            model="sonnet",
            system="sys",
            messages=[{"role": "user", "content": "hi"}],
            tools=[],
        )
    assert turn.cache_creation_input_tokens == 0
    assert turn.cache_read_input_tokens == 0
