"""Tests for OpenAI Codex API engine implementation."""

import os
from unittest.mock import MagicMock, patch

import httpx2
import pytest
from delegata.engines.codex import CodexEngine
from delegata.types import AgentProfile, TaskFile, TaskFrontmatter
from openai import APIStatusError


def _status_error(message: str, status: int) -> APIStatusError:
    """An OpenAI HTTP error carrying ``status_code``, as the SDK raises it.

    openai 3.x is built on ``httpx2``, so the response must be an ``httpx2`` one.
    """
    request = httpx2.Request("POST", "https://api.openai.com/v1/chat/completions")
    response = httpx2.Response(status, request=request)
    return APIStatusError(message, response=response, body=None)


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
    """Create a mock agent profile for Codex."""
    return AgentProfile(
        name="test-agent",
        role="Test agent",
        when_to_use="For testing",
        preamble="You are a test agent.",
        runtime="local",
        model="composer-2",
        engine="codex",
        output_contract="Return test results.",
        raw="",
    )


def test_engine_initialization():
    """Test that engine can be initialized with custom parameters."""
    engine = CodexEngine(max_retries=5, timeout=600)
    assert engine.max_retries == 5
    assert engine.timeout == 600


def test_engine_initialization_defaults():
    """Test that engine uses default parameters."""
    engine = CodexEngine()
    assert engine.max_retries == 3
    assert engine.timeout == 300


def test_get_api_key_from_env():
    """Test that API key is retrieved from environment."""
    with patch.dict(os.environ, {}, clear=True):
        engine = CodexEngine()

        with patch.dict(os.environ, {"OPENAI_API_KEY": "test-key"}):
            key = engine._get_api_key()
            assert key == "test-key"


def test_get_api_key_missing():
    """Test that missing API key raises error."""
    with patch.dict(os.environ, {}, clear=True):
        engine = CodexEngine()

        with pytest.raises(ValueError, match="OPENAI_API_KEY is not set"):
            engine._get_api_key()


def test_resolve_model_aliases():
    """Test that model aliases are resolved correctly."""
    engine = CodexEngine()

    # Test known aliases
    assert engine._resolve_model("opus") == "gpt-6.2-sol"
    assert engine._resolve_model("sonnet") == "gpt-6.1-terra"
    assert engine._resolve_model("haiku") == "gpt-6-luna"
    assert engine._resolve_model("composer-2") == "gpt-6.1-terra"

    # Test direct model names (passthrough)
    assert engine._resolve_model("gpt-6.2-sol") == "gpt-6.2-sol"
    assert engine._resolve_model("gpt-6-luna") == "gpt-6-luna"


# Cost calculation is centralized in models.calculate_cost (see test_models.py)


def test_is_retryable_error():
    """Test error classification for retry logic."""
    from openai import APITimeoutError, RateLimitError

    engine = CodexEngine()

    # Rate limit errors should be retryable
    rate_limit_error = RateLimitError(
        "Rate limit exceeded", response=MagicMock(status_code=429), body=None
    )
    assert engine._is_retryable_error(rate_limit_error)

    # Timeout errors should be retryable
    timeout_error = APITimeoutError(request=MagicMock())
    assert engine._is_retryable_error(timeout_error)

    # 5xx server errors should be retryable
    server_error = _status_error("Server error", 500)
    assert engine._is_retryable_error(server_error)

    # 4xx client errors should not be retryable
    client_error = _status_error("Bad request", 400)
    assert not engine._is_retryable_error(client_error)

    # Generic exceptions should not be retryable
    generic_error = Exception("Generic error")
    assert not engine._is_retryable_error(generic_error)


@pytest.mark.asyncio
async def test_run_success(mock_task, mock_profile):
    """Test successful task execution with token tracking."""
    with patch.dict(os.environ, {"OPENAI_API_KEY": "test-key"}):
        engine = CodexEngine()

        # Mock OpenAI client and streaming response
        mock_client = MagicMock()
        mock_stream = [
            # Content chunks
            MagicMock(
                choices=[MagicMock(delta=MagicMock(content="Hello "))], usage=None
            ),
            MagicMock(
                choices=[MagicMock(delta=MagicMock(content="world!"))], usage=None
            ),
            # Final chunk with usage data
            MagicMock(
                choices=[MagicMock(delta=MagicMock(content=None))],
                usage=MagicMock(prompt_tokens=100, completion_tokens=150),
            ),
        ]
        mock_client.chat.completions.create.return_value = iter(mock_stream)

        with patch("delegata.engines.codex.OpenAI", return_value=mock_client):
            result = await engine.run(mock_task, mock_profile, "Test prompt")

            # Verify result structure
            assert result["status"] == "completed"
            assert result["summary"] == "Hello world!"
            assert result["error"] is None
            assert result["tokens_input"] == 100
            assert result["tokens_output"] == 150
            assert result["tokens_total"] == 250
            assert result["cost_usd"] > 0
            assert (
                result["model"] == "gpt-6.1-terra"
            )  # composer-2 resolves to gpt-6.1-terra
            assert "codex-" in result["runId"]
            assert result["agentId"] == "codex-agent-test-agent"


@pytest.mark.asyncio
async def test_run_api_error(mock_task, mock_profile):
    """Test handling of API errors."""

    with patch.dict(os.environ, {"OPENAI_API_KEY": "test-key"}):
        engine = CodexEngine()

        # Mock OpenAI client to raise an error
        mock_client = MagicMock()
        error = _status_error("API Error", 400)
        mock_client.chat.completions.create.side_effect = error

        with patch("delegata.engines.codex.OpenAI", return_value=mock_client):
            result = await engine.run(mock_task, mock_profile, "Test prompt")

            # Verify error handling
            assert result["status"] == "error"
            assert result["summary"] == ""
            assert result["error"] is not None
            assert "API Error" in result["error"]
            assert result["tokens_input"] == 0
            assert result["tokens_output"] == 0
            assert result["tokens_total"] == 0
            assert result["cost_usd"] == 0.0


@pytest.mark.asyncio
async def test_run_missing_api_key(mock_task, mock_profile):
    """Test that missing API key is caught."""
    with patch.dict(os.environ, {}, clear=True):
        engine = CodexEngine()

        # Should raise ValueError when trying to get API key
        with pytest.raises(ValueError, match="OPENAI_API_KEY is not set"):
            await engine.run(mock_task, mock_profile, "Test prompt")
