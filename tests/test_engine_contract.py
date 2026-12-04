"""Parametric contract tests: every engine honors the EngineResult shape."""

import pytest
from delegata.engines.claude import ClaudeEngine
from delegata.engines.codex import CodexEngine
from delegata.engines.constants import ENGINES
from delegata.engines.gemini import GeminiEngine
from delegata.engines.index import ENGINE_CLASSES, get_engine
from tests.conftest import make_profile, make_task

REQUIRED_KEYS = {
    "status",
    "summary",
    "error",
    "runId",
    "agentId",
    "tokens_input",
    "tokens_output",
    "tokens_total",
    "cost_usd",
    "model",
}

ENGINE_CASES = [
    (ClaudeEngine, "claude"),
    (GeminiEngine, "gemini"),
    (CodexEngine, "codex"),
]


@pytest.mark.parametrize("engine_cls,engine_name", ENGINE_CASES)
@pytest.mark.asyncio
async def test_error_result_contract(engine_cls, engine_name, monkeypatch):
    """Error paths return the full EngineResult with zero tokens and matching IDs."""
    engine = engine_cls(max_retries=1)
    task = make_task()
    profile = make_profile(engine=engine_name)

    monkeypatch.setattr(engine, "_get_api_key", lambda: "test-key")

    async def failing_execute(prompt, model, api_key):
        raise RuntimeError("provider exploded")

    monkeypatch.setattr(engine, "_execute", failing_execute)

    result = await engine.run(task, profile, "prompt")

    assert REQUIRED_KEYS <= set(result.keys())
    assert result["status"] == "error"
    assert result["summary"] == ""
    assert "provider exploded" in result["error"]
    assert result["tokens_input"] == 0
    assert result["tokens_output"] == 0
    assert result["tokens_total"] == 0
    assert result["cost_usd"] == 0.0
    assert result["runId"].startswith(f"{engine_name}-")
    assert result["agentId"] == f"{engine_name}-agent-test-agent"


@pytest.mark.parametrize("engine_cls,engine_name", ENGINE_CASES)
@pytest.mark.asyncio
async def test_success_result_contract(engine_cls, engine_name, monkeypatch):
    """Success paths return tokens, cost, and matching IDs."""
    engine = engine_cls(max_retries=1)
    task = make_task()
    profile = make_profile(engine=engine_name)

    monkeypatch.setattr(engine, "_get_api_key", lambda: "test-key")

    async def ok_execute(prompt, model, api_key):
        return "output text", 100, 50

    monkeypatch.setattr(engine, "_execute", ok_execute)

    result = await engine.run(task, profile, "prompt")

    assert REQUIRED_KEYS <= set(result.keys())
    assert result["status"] == "completed"
    assert result["summary"] == "output text"
    assert result["error"] is None
    assert result["tokens_total"] == 150
    assert result["cost_usd"] >= 0
    assert result["engine"] == engine_name


def test_get_engine_factory():
    for name in ENGINES:
        assert isinstance(get_engine(name), ENGINE_CLASSES[name])


def test_get_engine_aliases():
    assert isinstance(get_engine("claude-code"), ClaudeEngine)


def test_removed_antigravity_alias_raises():
    with pytest.raises(ValueError, match="Unknown engine"):
        get_engine("antigravity")


def test_get_engine_unknown_raises():
    with pytest.raises(ValueError, match="Unknown engine"):
        get_engine("does-not-exist")
