"""Tests for run orchestration: status transitions and run logs (delegata/run.py)."""

from unittest.mock import AsyncMock, MagicMock, patch

import frontmatter
import pytest
from delegata import run as run_mod
from delegata.markdown import read_task_file, write_task_file
from delegata.paths import PATHS
from tests.conftest import make_task


def write_work_task(task):
    path = PATHS.work / f"{task.frontmatter.id}.md"
    write_task_file(path, task.frontmatter, task.body)
    return path


def success_result(**overrides):
    result = {
        "status": "completed",
        "summary": "All done.",
        "error": None,
        "runId": "test-run-1234",
        "agentId": "test-agent-research-default",
        "tokens_input": 100,
        "tokens_output": 200,
        "tokens_total": 300,
        "cost_usd": 0.0123,
        "model": "test-model",
    }
    result.update(overrides)
    return result


def mock_engine(result):
    engine = MagicMock()
    engine.run = AsyncMock(return_value=result)
    return engine


@pytest.mark.asyncio
async def test_run_success_holds_review_when_layer_b_required(tmp_paths, sample_agent):
    """With critic.mode unreviewed (default), knowledge+auto waits for Layer B."""
    (tmp_paths / "policies" / "rules.yaml").write_text(
        "type_inference:\n  code: [bug]\n  knowledge: [research]\n  ops: [email]\n"
        "default_type: knowledge\napproval:\n  required_types: [ops]\n"
        "  external_action_keywords: []\n"
        "status_after_success:\n  done:\n    - type: knowledge\n      approval: auto\n"
        "auto_done: []\n"
        "critic:\n  mode: unreviewed\n  max_daily_usd: 0.50\n  timeout_seconds: 60\n",
        encoding="utf-8",
    )
    task_path = write_work_task(make_task(task_id="task-k"))

    with patch.object(
        run_mod, "get_engine", return_value=mock_engine(success_result())
    ):
        await run_mod.run_task("task-k")

    updated = read_task_file(task_path)
    assert updated.frontmatter.status == "review"
    assert updated.frontmatter.critic_verdict == "pending"
    assert updated.frontmatter.last_run is not None
    assert updated.frontmatter.last_error is None


@pytest.mark.asyncio
async def test_run_success_transitions_to_done_when_critic_off(tmp_paths, sample_agent):
    (tmp_paths / "policies" / "rules.yaml").write_text(
        "type_inference:\n  code: [bug]\n  knowledge: [research]\n  ops: [email]\n"
        "default_type: knowledge\napproval:\n  required_types: [ops]\n"
        "  external_action_keywords: []\n"
        "status_after_success:\n  done:\n    - type: knowledge\n      approval: auto\n"
        "auto_done: []\n"
        'critic:\n  mode: "off"\n  max_daily_usd: 0.50\n  timeout_seconds: 60\n',
        encoding="utf-8",
    )
    task_path = write_work_task(make_task(task_id="task-k-off"))

    with patch.object(
        run_mod, "get_engine", return_value=mock_engine(success_result())
    ):
        await run_mod.run_task("task-k-off")

    updated = read_task_file(task_path)
    assert updated.frontmatter.status == "done"
    assert updated.frontmatter.critic_verdict is None
    assert updated.frontmatter.last_run is not None
    assert updated.frontmatter.last_error is None


@pytest.mark.asyncio
async def test_run_success_transitions_to_review_for_ops(tmp_paths, sample_agent):
    task_path = write_work_task(
        make_task(task_id="task-o", task_type="ops", agent="research-default")
    )

    with patch.object(
        run_mod, "get_engine", return_value=mock_engine(success_result())
    ):
        await run_mod.run_task("task-o")

    updated = read_task_file(task_path)
    assert updated.frontmatter.status == "review"


@pytest.mark.asyncio
async def test_run_failure_blocks_task_and_dependents(tmp_paths, sample_agent, capsys):
    task_path = write_work_task(make_task(task_id="task-fail"))
    dependent_path = write_work_task(
        make_task(task_id="task-dependent", depends_on=["task-fail"])
    )

    error_result = success_result(
        status="error", summary="", error="API key not valid.\nExtra detail"
    )
    with patch.object(run_mod, "get_engine", return_value=mock_engine(error_result)):
        result = await run_mod.run_task("task-fail")

    assert result.status == "error"

    failed = read_task_file(task_path)
    assert failed.frontmatter.status == "blocked"
    assert "API key not valid" in (failed.frontmatter.last_error or "")

    dependent = read_task_file(dependent_path)
    assert dependent.frontmatter.status == "blocked"
    assert "task-fail" in (dependent.frontmatter.last_error or "")

    captured = capsys.readouterr()
    assert "Run failed: API key not valid." in captured.out
    assert "Log:" in captured.out


@pytest.mark.asyncio
async def test_missing_key_keeps_task_queued(
    tmp_paths, sample_agent, monkeypatch, capsys
):
    """Pre-flight config failure must not leave the task stuck in running."""
    from delegata.engines.base import BaseRetryEngine

    task_path = write_work_task(make_task(task_id="task-nokey"))

    class NoKeyEngine(BaseRetryEngine):
        engine_name = "gemini"
        display_name = "Gemini"

        def _get_api_key(self) -> str:
            raise ValueError(
                "GEMINI_API_KEY is not set for Gemini.\n"
                "Set it with: delegata config credentials set GEMINI_API_KEY"
            )

        async def _execute(self, prompt, model, api_key):
            raise AssertionError("should not execute")

    with patch.object(run_mod, "get_engine", return_value=NoKeyEngine()):
        result = await run_mod.run_task("task-nokey")

    assert result.status == "error"
    assert "GEMINI_API_KEY" in result.message
    assert "credentials set" in result.message

    updated = read_task_file(task_path)
    assert updated.frontmatter.status == "queued"

    captured = capsys.readouterr()
    assert "GEMINI_API_KEY is not set" in captured.err
    assert "Traceback" not in captured.err
    assert "Traceback" not in captured.out


@pytest.mark.asyncio
async def test_api_key_resolved_once_including_orchestrator_retry(
    tmp_paths, sample_agent
):
    """Preflight + run + orchestrator retry share one `_get_api_key` call."""
    from delegata.engines.base import BaseRetryEngine

    write_work_task(make_task(task_id="task-key-once"))

    class CountingEngine(BaseRetryEngine):
        engine_name = "gemini"
        display_name = "Gemini"

        def __init__(self):
            super().__init__(max_retries=1)
            self.get_api_key_calls = 0
            self._execute_calls = 0

        def _get_api_key(self) -> str:
            self.get_api_key_calls += 1
            return "test-key"

        async def _execute(self, prompt, model, api_key):
            self._execute_calls += 1
            if self._execute_calls == 1:
                raise Exception("429 rate limit")
            return ("ok after retry", 1, 1)

    engine = CountingEngine()
    with patch.object(run_mod, "get_engine", return_value=engine):
        result = await run_mod.run_task("task-key-once")

    assert result.status == "completed"
    assert engine.get_api_key_calls == 1
    assert engine._execute_calls == 2


@pytest.mark.asyncio
async def test_unexpected_engine_exception_unblocks_running(
    tmp_paths, sample_agent, capsys
):
    task_path = write_work_task(make_task(task_id="task-boom"))

    engine = MagicMock()
    engine.run = AsyncMock(side_effect=RuntimeError("connection reset"))
    # Pretend it is not a BaseRetryEngine so preflight skips key resolution
    with patch.object(run_mod, "resolve_backend", return_value=engine):
        result = await run_mod.run_task("task-boom")

    assert result.status == "error"
    updated = read_task_file(task_path)
    assert updated.frontmatter.status == "blocked"
    assert "connection reset" in (updated.frontmatter.last_error or "")
    captured = capsys.readouterr()
    assert "Run failed: connection reset" in captured.err


@pytest.mark.asyncio
async def test_run_blocked_by_policy(tmp_paths, sample_agent):
    write_work_task(make_task(task_id="task-gated", approval="required"))

    result = await run_mod.run_task("task-gated")
    assert result.status == "blocked"
    assert "approval" in result.message.lower()

    # Task not touched
    updated = read_task_file(PATHS.work / "task-gated.md")
    assert updated.frontmatter.status == "queued"


@pytest.mark.asyncio
async def test_run_no_task(tmp_paths):
    result = await run_mod.run_task(None)
    assert result.status == "no_task"


@pytest.mark.asyncio
async def test_run_log_shape(tmp_paths, sample_agent):
    write_work_task(make_task(task_id="task-log"))

    with patch.object(
        run_mod, "get_engine", return_value=mock_engine(success_result())
    ):
        await run_mod.run_task("task-log")

    logs = list(PATHS.runs.glob("task-log-*.md"))
    assert len(logs) == 1

    post = frontmatter.load(logs[0])
    assert post.metadata["task_id"] == "task-log"
    assert post.metadata["run_id"] == "test-run-1234"
    assert post.metadata["status"] == "completed"
    assert post.metadata["tokens_input"] == 100
    assert post.metadata["tokens_output"] == 200
    assert post.metadata["tokens_total"] == 300
    assert post.metadata["cost_usd"] == 0.0123
    assert post.metadata["model"] == "test-model"
    assert "All done." in post.content


@pytest.mark.asyncio
async def test_dry_run_does_not_invoke_engine(tmp_paths, sample_agent, capsys):
    write_work_task(make_task(task_id="task-dry"))

    engine = mock_engine(success_result())
    with patch.object(run_mod, "get_engine", return_value=engine):
        await run_mod.run_task("task-dry", dry_run=True)

    engine.run.assert_not_called()
    captured = capsys.readouterr()
    assert "Dry run" in captured.out
    assert "task-dry" in captured.out

    # Status unchanged
    updated = read_task_file(PATHS.work / "task-dry.md")
    assert updated.frontmatter.status == "queued"
