"""Tests for Claude API engine implementation."""

import os
from unittest.mock import MagicMock, Mock, patch

import pytest
from delegata.engines.claude import ClaudeEngine
from delegata.types import AgentProfile, TaskFile, TaskFrontmatter


@pytest.fixture
def mock_task():
    """Create a mock task for testing."""
    frontmatter = TaskFrontmatter(
        id="test-task",
        title="Test Task",
        type="knowledge",
        status="queued",
        priority="normal",
        agent="research-default",
        approval="auto",
        created="2026-06-03",
    )
    return TaskFile(
        path="/tmp/test-task.md", frontmatter=frontmatter, body="Test task body"
    )


@pytest.fixture
def mock_profile():
    """Create a mock agent profile."""
    return AgentProfile(
        name="test-agent",
        role="Test agent",
        when_to_use="For testing",
        preamble="You are a test agent.",
        runtime="local",
        model="composer-2",
        engine="claude",
        output_contract="Return test results.",
        raw="",
    )


def test_engine_initialization():
    """Test that engine can be initialized with custom parameters."""
    with patch.dict(os.environ, {}, clear=True):
        engine = ClaudeEngine(max_retries=5, timeout=600)
        assert engine.max_retries == 5
        assert engine.timeout == 600
        assert not engine.use_bedrock


def test_engine_initialization_defaults():
    """Test that engine uses default parameters."""
    with patch.dict(os.environ, {}, clear=True):
        engine = ClaudeEngine()
        assert engine.max_retries == 3
        assert engine.timeout == 300
        assert not engine.use_bedrock


def test_engine_initialization_bedrock():
    """Test that engine detects Bedrock mode."""
    with patch.dict(os.environ, {"CLAUDE_CODE_USE_BEDROCK": "1"}):
        engine = ClaudeEngine()
        assert engine.use_bedrock


def test_get_api_key_from_env():
    """Test that API key is retrieved from environment."""
    with patch.dict(os.environ, {}, clear=True):
        engine = ClaudeEngine()

        with patch.dict(os.environ, {"ANTHROPIC_API_KEY": "test-key"}):
            key = engine._get_api_key()
            assert key == "test-key"


def test_get_api_key_missing():
    """Test that missing API key raises error."""
    with patch.dict(os.environ, {}, clear=True):
        engine = ClaudeEngine()

        with pytest.raises(ValueError, match="ANTHROPIC_API_KEY is not set"):
            engine._get_api_key()


def test_get_api_key_bedrock():
    """Test that Bedrock mode doesn't require ANTHROPIC_API_KEY."""
    with patch.dict(
        os.environ,
        {"CLAUDE_CODE_USE_BEDROCK": "1", "AWS_BEARER_TOKEN_BEDROCK": "test-token"},
    ):
        engine = ClaudeEngine()
        key = engine._get_api_key()
        assert key == "test-token"


def test_resolve_model_aliases():
    """Test that model aliases are resolved correctly for direct API."""
    with patch.dict(os.environ, {}, clear=True):
        engine = ClaudeEngine()

        assert engine._resolve_model("opus") == "claude-opus-5-5"
        assert engine._resolve_model("sonnet") == "claude-sonnet-5-5"
        assert engine._resolve_model("haiku") == "claude-haiku-5-5"
        assert engine._resolve_model("composer-2") == "claude-sonnet-5-5"
        assert engine._resolve_model("claude-sonnet-5-5") == "claude-sonnet-5-5"


def test_resolve_model_aliases_bedrock():
    """Test that model aliases are resolved to Bedrock IDs."""
    with patch.dict(os.environ, {"CLAUDE_CODE_USE_BEDROCK": "1"}):
        engine = ClaudeEngine()

        assert engine._resolve_model("sonnet") == "anthropic.claude-sonnet-5-5"
        assert engine._resolve_model("haiku") == "anthropic.claude-haiku-5-5"
        assert engine._resolve_model("opus") == "anthropic.claude-opus-5-5"
        assert (
            engine._resolve_model("claude-sonnet-3-5")
            == "anthropic.claude-3-5-sonnet-20241022-v2:0"
        )


# Cost calculation is centralized in models.calculate_cost (see test_models.py)


def test_is_retryable_error():
    """Test retry logic for different error types."""
    from anthropic import APIConnectionError, APIError, APITimeoutError, RateLimitError

    engine = ClaudeEngine()

    # Retryable errors - use Mock for exception instances
    conn_error = Mock(spec=APIConnectionError)
    timeout_error = Mock(spec=APITimeoutError)
    rate_error = Mock(spec=RateLimitError)

    assert engine._is_retryable_error(conn_error)
    assert engine._is_retryable_error(timeout_error)
    assert engine._is_retryable_error(rate_error)

    # 5xx errors should be retryable
    error_5xx = Mock(spec=APIError)
    error_5xx.status_code = 500
    assert engine._is_retryable_error(error_5xx)

    # 4xx errors should not be retryable
    error_4xx = Mock(spec=APIError)
    error_4xx.status_code = 400
    assert not engine._is_retryable_error(error_4xx)

    # Generic exceptions not retryable
    assert not engine._is_retryable_error(ValueError("bad value"))


@pytest.mark.asyncio
async def test_run_success(mock_task, mock_profile):
    """Test successful task execution with mocked API."""
    with patch.dict(os.environ, {"ANTHROPIC_API_KEY": "test-key"}, clear=True):
        engine = ClaudeEngine()

        # Mock the Anthropic client and streaming
        mock_message = Mock()
        mock_message.usage = Mock(input_tokens=100, output_tokens=50)

        mock_stream = MagicMock()
        mock_stream.__enter__ = Mock(return_value=mock_stream)
        mock_stream.__exit__ = Mock(return_value=None)
        mock_stream.text_stream = ["Hello", " ", "world", "!"]
        mock_stream.get_final_message = Mock(return_value=mock_message)

        with patch("delegata.engines.claude.Anthropic") as mock_anthropic:
            mock_client = Mock()
            mock_client.messages.stream = Mock(return_value=mock_stream)
            mock_anthropic.return_value = mock_client

            result = await engine.run(mock_task, mock_profile, "Test prompt")

            assert result["status"] == "completed"
            assert result["summary"] == "Hello world!"
            assert result["error"] is None
            assert result["tokens_input"] == 100
            assert result["tokens_output"] == 50
            assert result["tokens_total"] == 150
            assert result["model"] == "claude-sonnet-5-5"
            assert "runId" in result
            assert "agentId" in result


@pytest.mark.asyncio
async def test_run_stream_kwargs_match_sdk_signature(mock_task, mock_profile):
    """The kwargs sent to messages.stream must be accepted by the real SDK method.

    The SDK dropped ``temperature`` from ``messages.stream``; mocks alone hide that.
    """
    import inspect

    from anthropic import Anthropic

    real_stream = Anthropic(api_key="test-key").messages.stream

    with patch.dict(os.environ, {"ANTHROPIC_API_KEY": "test-key"}, clear=True):
        engine = ClaudeEngine()
        mock_message = Mock()
        mock_message.usage = Mock(input_tokens=1, output_tokens=1)
        mock_stream = MagicMock()
        mock_stream.__enter__ = Mock(return_value=mock_stream)
        mock_stream.__exit__ = Mock(return_value=None)
        mock_stream.text_stream = ["ok"]
        mock_stream.get_final_message = Mock(return_value=mock_message)

        with patch("delegata.engines.claude.Anthropic") as mock_anthropic:
            mock_client = Mock()
            mock_client.messages.stream = Mock(return_value=mock_stream)
            mock_anthropic.return_value = mock_client

            result = await engine.run(mock_task, mock_profile, "Test prompt")

            assert result["status"] == "completed"
            kwargs = mock_client.messages.stream.call_args.kwargs
            inspect.signature(real_stream).bind(**kwargs)


@pytest.mark.asyncio
async def test_run_api_error(mock_task, mock_profile):
    """Test that API errors are handled gracefully."""
    from anthropic import APIError

    with patch.dict(os.environ, {"ANTHROPIC_API_KEY": "test-key"}, clear=True):
        engine = ClaudeEngine(max_retries=1)  # Reduce retries for faster test

        with patch("delegata.engines.claude.Anthropic") as mock_anthropic:
            mock_client = Mock()
            # Create a mock error with the required attributes
            error = Mock(spec=APIError)
            error.status_code = 400
            error.__str__ = Mock(return_value="Invalid request")
            mock_client.messages.stream.side_effect = error
            mock_anthropic.return_value = mock_client

            result = await engine.run(mock_task, mock_profile, "Test prompt")

            assert result["status"] == "error"
            assert result["tokens_total"] == 0
            assert result["cost_usd"] == 0.0


@pytest.mark.asyncio
async def test_complete_tool_turn(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    engine = ClaudeEngine()

    text_block = Mock()
    text_block.type = "text"
    text_block.text = "calling"
    tool_block = Mock()
    tool_block.type = "tool_use"
    tool_block.id = "tu1"
    tool_block.name = "list_tasks"
    tool_block.input = {}
    response = Mock()
    response.content = [text_block, tool_block]
    response.usage = Mock(input_tokens=10, output_tokens=5)
    response.stop_reason = "tool_use"

    with patch("delegata.engines.claude.Anthropic") as mock_anthropic:
        client = Mock()
        client.messages.create.return_value = response
        mock_anthropic.return_value = client
        turn = await engine.complete(
            model="sonnet",
            system="sys",
            messages=[{"role": "user", "content": "hi"}],
            tools=[{"name": "list_tasks", "input_schema": {"type": "object"}}],
        )
    assert turn.tool_calls[0].name == "list_tasks"
    assert turn.tokens_input == 10


@pytest.mark.asyncio
async def test_run_missing_api_key(mock_task, mock_profile):
    """Test that missing API key is caught early."""
    with patch.dict(os.environ, {}, clear=True):
        engine = ClaudeEngine()

        # Should raise ValueError before attempting API call
        with pytest.raises(ValueError, match="ANTHROPIC_API_KEY"):
            await engine.run(mock_task, mock_profile, "Test prompt")
