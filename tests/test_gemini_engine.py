"""Tests for the Google Gemini engine implementation (formerly Antigravity)."""

from unittest.mock import MagicMock, patch

import pytest
from delegata.engines.gemini import GeminiEngine
from tests.conftest import make_profile, make_task


@pytest.fixture
def mock_task():
    return make_task()


@pytest.fixture
def mock_profile():
    return make_profile(engine="gemini")


def test_engine_initialization():
    engine = GeminiEngine(max_retries=5, timeout=600)
    assert engine.max_retries == 5
    assert engine.timeout == 600


def test_engine_initialization_defaults():
    engine = GeminiEngine()
    assert engine.max_retries == 3
    assert engine.timeout == 300


def test_get_api_key_from_gemini_key(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-gemini-key")
    engine = GeminiEngine()
    assert engine._get_api_key() == "test-gemini-key"


def test_get_api_key_fallback_to_antigravity(monkeypatch):
    monkeypatch.setenv("ANTIGRAVITY_API_KEY", "legacy-key")
    engine = GeminiEngine()
    assert engine._get_api_key() == "legacy-key"


def test_get_api_key_missing():
    engine = GeminiEngine()
    with pytest.raises(ValueError, match="GEMINI_API_KEY is not set"):
        engine._get_api_key()


def test_resolve_model_aliases():
    engine = GeminiEngine()

    assert engine._resolve_model("opus") == "gemini-4-hydrogen"
    assert engine._resolve_model("sonnet") == "gemini-3.8-flash"
    assert engine._resolve_model("haiku") == "gemini-3.5-flash-lite"
    assert engine._resolve_model("composer-2") == "gemini-3.8-flash"

    # Direct model names pass through
    assert engine._resolve_model("gemini-3.8-flash") == "gemini-3.8-flash"
    assert engine._resolve_model("gemini-4-hydrogen") == "gemini-4-hydrogen"
    assert engine._resolve_model("antigravity-preview-1") == "antigravity-preview-1"

    # Unknown non-gemini names fall back to the default model
    assert engine._resolve_model("unknown-model") == "gemini-3.8-flash"


def test_is_retryable_error():
    engine = GeminiEngine()

    assert engine._is_retryable_error(Exception("Rate limit exceeded")) is True
    assert engine._is_retryable_error(Exception("Request timeout")) is True
    assert engine._is_retryable_error(Exception("500 Internal Server Error")) is True
    assert engine._is_retryable_error(Exception("429 Too Many Requests")) is True
    assert engine._is_retryable_error(Exception("400 Bad Request")) is False
    assert engine._is_retryable_error(Exception("Generic error")) is False


@pytest.mark.asyncio
async def test_run_success(mock_task, mock_profile, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    engine = GeminiEngine()

    mock_client = MagicMock()
    mock_response = MagicMock()
    mock_response.text = "Hello from Gemini!"
    mock_response.usage_metadata = MagicMock(
        prompt_token_count=100,
        candidates_token_count=150,
    )
    mock_client.models.generate_content.return_value = mock_response

    with patch("delegata.engines.gemini.genai.Client", return_value=mock_client):
        result = await engine.run(mock_task, mock_profile, "Test prompt")

    assert result["status"] == "completed"
    assert result["summary"] == "Hello from Gemini!"
    assert result["error"] is None
    assert result["tokens_input"] == 100
    assert result["tokens_output"] == 150
    assert result["tokens_total"] == 250
    assert result["cost_usd"] > 0
    assert result["model"] == "gemini-3.8-flash"
    assert result["runId"].startswith("gemini-")
    assert result["agentId"] == "gemini-agent-test-agent"


@pytest.mark.asyncio
async def test_run_api_error(mock_task, mock_profile, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    engine = GeminiEngine()

    mock_client = MagicMock()
    mock_client.models.generate_content.side_effect = Exception(
        "API Error: Invalid request"
    )

    with patch("delegata.engines.gemini.genai.Client", return_value=mock_client):
        result = await engine.run(mock_task, mock_profile, "Test prompt")

    assert result["status"] == "error"
    assert result["summary"] == ""
    error = result["error"]
    assert error is not None
    assert "API Error" in error
    assert result["tokens_total"] == 0
    assert result["cost_usd"] == 0.0


@pytest.mark.asyncio
async def test_run_missing_api_key(mock_task, mock_profile):
    engine = GeminiEngine()
    with pytest.raises(ValueError, match="GEMINI_API_KEY is not set"):
        await engine.run(mock_task, mock_profile, "Test prompt")


@pytest.mark.asyncio
async def test_run_retryable_error_succeeds_on_retry(
    mock_task, mock_profile, monkeypatch
):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    engine = GeminiEngine(max_retries=3)

    mock_client = MagicMock()
    mock_response = MagicMock()
    mock_response.text = "Success after retry!"
    mock_response.usage_metadata = MagicMock(
        prompt_token_count=50,
        candidates_token_count=75,
    )
    mock_client.models.generate_content.side_effect = [
        Exception("429 Rate limit exceeded"),
        mock_response,
    ]

    with (
        patch("delegata.engines.gemini.genai.Client", return_value=mock_client),
        patch.object(engine, "_exponential_backoff", return_value=None),
    ):
        result = await engine.run(mock_task, mock_profile, "Test prompt")

    assert result["status"] == "completed"
    assert result["summary"] == "Success after retry!"
    assert result["tokens_total"] == 125


@pytest.mark.asyncio
async def test_complete_function_call(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    engine = GeminiEngine()

    fn = MagicMock()
    fn.name = "list_tasks"
    fn.args = {}
    part = MagicMock()
    part.function_call = fn
    part.text = None
    content = MagicMock()
    content.parts = [part]
    candidate = MagicMock()
    candidate.content = content
    response = MagicMock()
    response.candidates = [candidate]
    response.text = None
    response.usage_metadata = MagicMock(prompt_token_count=3, candidates_token_count=2)

    mock_client = MagicMock()
    mock_client.models.generate_content.return_value = response
    with patch("delegata.engines.gemini.genai.Client", return_value=mock_client):
        turn = await engine.complete(
            model="composer-2",
            system="sys",
            messages=[{"role": "user", "content": "hi"}],
            tools=[
                {
                    "name": "list_tasks",
                    "description": "list",
                    "input_schema": {"type": "object", "properties": {}},
                }
            ],
        )
    assert turn.tool_calls[0].name == "list_tasks"
    assert turn.stop_reason == "tool_use"


def test_gemini_contents_from_messages():
    from delegata.engines.gemini import _gemini_contents_from_messages

    contents = _gemini_contents_from_messages(
        [
            {"role": "user", "content": "hello"},
            {
                "role": "assistant",
                "content": [
                    {"type": "text", "text": "hi"},
                    {"type": "tool_use", "name": "list_tasks", "input": {}},
                ],
            },
            {
                "role": "user",
                "content": [
                    {
                        "type": "tool_result",
                        "name": "list_tasks",
                        "content": "{}",
                    }
                ],
            },
            {"role": "assistant", "content": [{"type": "text", "text": "done"}]},
        ]
    )
    assert contents[0]["role"] == "user"
    assert any("function_call" in str(c) for c in contents)
    assert any("function_response" in str(c) for c in contents)


def test_thought_signature_on_function_call_survives_into_contents():
    """function_call Part thought_signature is returned on the rebuilt Part."""
    import base64

    from delegata.engines.gemini import _gemini_contents_from_messages

    raw_sig = b"fc-signature-bytes"
    encoded = base64.b64encode(raw_sig).decode("ascii")
    contents = _gemini_contents_from_messages(
        [
            {
                "role": "assistant",
                "content": [
                    {
                        "type": "tool_use",
                        "id": "gemini-0-list_tasks",
                        "name": "list_tasks",
                        "input": {"status": "open"},
                        "thought_signature": encoded,
                    }
                ],
            }
        ]
    )
    assert len(contents) == 1
    part = contents[0]["parts"][0]
    assert part["function_call"]["name"] == "list_tasks"
    assert part["thought_signature"] == raw_sig


def test_thought_signature_on_text_part_survives_into_contents():
    """text Part thought_signature is returned unchanged and parts are not merged."""
    import base64

    from delegata.engines.gemini import _gemini_contents_from_messages

    sig_a = base64.b64encode(b"text-sig-a").decode("ascii")
    sig_b = base64.b64encode(b"text-sig-b").decode("ascii")
    contents = _gemini_contents_from_messages(
        [
            {
                "role": "assistant",
                "content": [
                    {"type": "text", "text": "first", "thought_signature": sig_a},
                    {"type": "text", "text": "second", "thought_signature": sig_b},
                ],
            }
        ]
    )
    parts = contents[0]["parts"]
    assert len(parts) == 2
    assert parts[0] == {
        "text": "first",
        "thought_signature": b"text-sig-a",
    }
    assert parts[1] == {
        "text": "second",
        "thought_signature": b"text-sig-b",
    }


def test_thought_signature_session_json_round_trip(tmp_paths):
    """base64 thought_signature survives save_session / load_session JSON."""
    import base64
    import json

    from delegata.clone import CloneSession, load_session, save_session
    from delegata.engines.gemini import _gemini_contents_from_messages

    encoded = base64.b64encode(b"persist-me").decode("ascii")
    messages = [
        {"role": "user", "content": "hi"},
        {
            "role": "assistant",
            "content": [
                {
                    "type": "tool_use",
                    "id": "gemini-0-x",
                    "name": "list_tasks",
                    "input": {},
                    "thought_signature": encoded,
                }
            ],
        },
    ]
    # Ensure the payload is JSON-serializable (no raw bytes).
    json.dumps(messages)

    session = CloneSession(
        session_id="sig-roundtrip",
        messages=messages,
        engine_name="gemini",
        model="sonnet",
    )
    save_session(session)
    loaded = load_session("sig-roundtrip")
    assert loaded.messages[1]["content"][0]["thought_signature"] == encoded

    rebuilt = _gemini_contents_from_messages(loaded.messages)
    assert rebuilt[1]["parts"][0]["thought_signature"] == b"persist-me"


def test_missing_thought_signature_does_not_crash():
    """Old sessions without signatures rebuild locally without raising."""
    from delegata.engines.gemini import _gemini_contents_from_messages

    contents = _gemini_contents_from_messages(
        [
            {
                "role": "assistant",
                "content": [
                    {"type": "text", "text": "legacy"},
                    {"type": "tool_use", "name": "list_tasks", "input": {}},
                ],
            }
        ]
    )
    parts = contents[0]["parts"]
    assert "thought_signature" not in parts[0]
    assert "thought_signature" not in parts[1]


@pytest.mark.asyncio
async def test_complete_captures_thought_signature(monkeypatch):
    """complete() stores opaque thought_signature on tool_use and text blocks."""
    import base64

    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    engine = GeminiEngine()

    fn = MagicMock()
    fn.name = "list_tasks"
    fn.args = {"x": 1}
    tool_part = MagicMock()
    tool_part.function_call = fn
    tool_part.text = None
    tool_part.thought_signature = b"tool-sig"
    text_part = MagicMock()
    text_part.function_call = None
    text_part.text = "thinking aloud"
    text_part.thought_signature = b"text-sig"
    content = MagicMock()
    content.parts = [text_part, tool_part]
    candidate = MagicMock()
    candidate.content = content
    response = MagicMock()
    response.candidates = [candidate]
    response.text = None
    response.usage_metadata = MagicMock(prompt_token_count=1, candidates_token_count=2)

    mock_client = MagicMock()
    mock_client.models.generate_content.return_value = response
    with patch("delegata.engines.gemini.genai.Client", return_value=mock_client):
        turn = await engine.complete(
            model="composer-2",
            system="sys",
            messages=[{"role": "user", "content": "hi"}],
            tools=[
                {
                    "name": "list_tasks",
                    "description": "list",
                    "input_schema": {"type": "object", "properties": {}},
                }
            ],
        )

    assert turn.raw_content[0]["thought_signature"] == base64.b64encode(
        b"text-sig"
    ).decode("ascii")
    assert turn.raw_content[1]["thought_signature"] == base64.b64encode(
        b"tool-sig"
    ).decode("ascii")


@pytest.mark.asyncio
async def test_complete_text_only(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    engine = GeminiEngine()
    response = MagicMock()
    response.candidates = []
    response.text = "plain text"
    response.usage_metadata = MagicMock(prompt_token_count=1, candidates_token_count=2)
    mock_client = MagicMock()
    mock_client.models.generate_content.return_value = response
    with patch("delegata.engines.gemini.genai.Client", return_value=mock_client):
        await engine.complete(
            model="composer-2",
            system="sys",
            messages=[{"role": "user", "content": "hi"}],
            tools=[],
        )


@pytest.mark.asyncio
async def test_complete_text_part(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    engine = GeminiEngine()
    part = MagicMock()
    part.function_call = None
    part.text = "from part"
    content = MagicMock()
    content.parts = [part]
    candidate = MagicMock()
    candidate.content = content
    response = MagicMock()
    response.candidates = [candidate]
    response.text = None
    response.usage_metadata = None
    mock_client = MagicMock()
    mock_client.models.generate_content.return_value = response
    with patch("delegata.engines.gemini.genai.Client", return_value=mock_client):
        turn = await engine.complete(
            model="composer-2",
            system="sys",
            messages=[
                {
                    "role": "user",
                    "content": [{"type": "text", "text": "q"}],
                }
            ],
            tools=[],
        )
    assert "from part" in turn.text
    assert turn.tokens_input == 0


def test_thought_signature_for_part_valid_base64_str():
    import base64

    from delegata.engines.gemini import _thought_signature_for_part

    raw = b"ok-sig"
    encoded = base64.b64encode(raw).decode("ascii")
    assert (
        _thought_signature_for_part({"type": "tool_use", "thought_signature": encoded})
        == raw
    )


def test_thought_signature_for_part_bytes():
    from delegata.engines.gemini import _thought_signature_for_part

    raw = b"bytes-sig"
    assert (
        _thought_signature_for_part({"type": "text", "thought_signature": raw}) == raw
    )


def test_thought_signature_for_part_empty():
    from delegata.engines.gemini import _thought_signature_for_part

    assert _thought_signature_for_part({"type": "text"}) is None
    assert (
        _thought_signature_for_part({"type": "text", "thought_signature": ""}) is None
    )
    assert (
        _thought_signature_for_part({"type": "text", "thought_signature": b""}) is None
    )


def test_thought_signature_for_part_invalid_base64_warns(caplog):
    import logging

    from delegata.engines.gemini import _thought_signature_for_part

    with caplog.at_level(logging.WARNING, logger="delegata.engines.gemini"):
        result = _thought_signature_for_part(
            {"type": "tool_use", "thought_signature": "!!!not-base64!!!"}
        )
    assert result is None
    assert any("malformed thought_signature" in r.message for r in caplog.records)
    assert any("tool_use" in r.message for r in caplog.records)
    # Never log the signature payload itself.
    assert all("!!!not-base64!!!" not in r.message for r in caplog.records)


def test_thought_signature_for_part_unexpected_type_warns(caplog):
    import logging

    from delegata.engines.gemini import _thought_signature_for_part

    with caplog.at_level(logging.WARNING, logger="delegata.engines.gemini"):
        result = _thought_signature_for_part(
            {"type": "text", "thought_signature": {"nested": True}}
        )
    assert result is None
    assert any("unexpected type" in r.message for r in caplog.records)
    assert any("text" in r.message for r in caplog.records)


def test_mixed_tool_use_plus_text_stays_one_model_content():
    """Model turns may keep text + functionCall in one Content (Gemini docs)."""
    from delegata.engines.gemini import _gemini_contents_from_messages

    contents = _gemini_contents_from_messages(
        [
            {
                "role": "assistant",
                "content": [
                    {"type": "text", "text": "calling tool"},
                    {
                        "type": "tool_use",
                        "id": "call-1",
                        "name": "list_tasks",
                        "input": {"status": "open"},
                    },
                ],
            }
        ]
    )
    assert len(contents) == 1
    assert contents[0]["role"] == "model"
    parts = contents[0]["parts"]
    assert len(parts) == 2
    assert parts[0] == {"text": "calling tool"}
    assert parts[1]["function_call"]["name"] == "list_tasks"
    assert parts[1]["function_call"]["args"] == {"status": "open"}


def test_mixed_tool_result_plus_text_splits_user_contents():
    """functionResponse + trailing text must be separate user Contents."""
    from delegata.engines.gemini import _gemini_contents_from_messages

    contents = _gemini_contents_from_messages(
        [
            {
                "role": "user",
                "content": [
                    {
                        "type": "tool_result",
                        "tool_use_id": "call-1",
                        "name": "list_tasks",
                        "content": "[]",
                    },
                    {"type": "text", "text": "continue please"},
                ],
            }
        ]
    )
    assert len(contents) == 2
    assert contents[0]["role"] == "user"
    assert contents[1]["role"] == "user"
    assert "function_response" in contents[0]["parts"][0]
    assert contents[0]["parts"][0]["function_response"]["name"] == "list_tasks"
    assert contents[1]["parts"] == [{"text": "continue please"}]


def test_parallel_tool_results_stay_one_user_content():
    from delegata.engines.gemini import _gemini_contents_from_messages

    contents = _gemini_contents_from_messages(
        [
            {
                "role": "user",
                "content": [
                    {
                        "type": "tool_result",
                        "name": "list_tasks",
                        "content": "a",
                    },
                    {
                        "type": "tool_result",
                        "name": "briefing",
                        "content": "b",
                    },
                ],
            }
        ]
    )
    assert len(contents) == 1
    assert contents[0]["role"] == "user"
    assert len(contents[0]["parts"]) == 2
    assert contents[0]["parts"][0]["function_response"]["name"] == "list_tasks"
    assert contents[0]["parts"][1]["function_response"]["name"] == "briefing"


def test_function_response_name_resolved_from_tool_use_id():
    """When tool_result lacks name, resolve from matching tool_use id."""
    from delegata.engines.gemini import _gemini_contents_from_messages

    contents = _gemini_contents_from_messages(
        [
            {
                "role": "assistant",
                "content": [
                    {
                        "type": "tool_use",
                        "id": "gemini-0-list_tasks",
                        "name": "list_tasks",
                        "input": {},
                    }
                ],
            },
            {
                "role": "user",
                "content": [
                    {
                        "type": "tool_result",
                        "tool_use_id": "gemini-0-list_tasks",
                        "content": "{}",
                    }
                ],
            },
        ]
    )
    fr = contents[1]["parts"][0]["function_response"]
    assert fr["name"] == "list_tasks"
    assert fr["response"] == {"result": "{}"}


def test_clone_tool_loop_sets_name_on_tool_result():
    """Document that clone.py always writes name on tool_result blocks."""
    import inspect

    import delegata.clone as clone_mod

    source = inspect.getsource(clone_mod.run_clone_turn)
    assert '"type": "tool_result"' in source or "'type': 'tool_result'" in source
    assert '"name": call.name' in source or "'name': call.name" in source
