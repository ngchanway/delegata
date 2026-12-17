"""Subagent spawn: isolation, brief validation, retry caps, concurrency."""

import asyncio
from unittest.mock import AsyncMock

import pytest
from delegata.run import RunResult
from delegata.subagents import MAX_CONCURRENT, MAX_FIX_RETRIES, spawn_subagent
from delegata.tasks import find_task_by_id, list_work_tasks
from tests.conftest import SAMPLE_AGENT_MD


def _brief(**kwargs):
    base = {
        "objective": "Research best practices for task triage systems",
        "output_format": "short memo",
        "boundaries": "Stay in-repo. No external messages.",
        "project": "delegata",
        "acceptance": ["Has a summary", "Names sources"],
        "title": kwargs.pop("title", None),
        "agent": "research-default",
        "type": "knowledge",
    }
    base.update(kwargs)
    if not base.get("title"):
        base.pop("title")
    return base


@pytest.mark.asyncio
async def test_spawn_rejects_vague_brief(tmp_paths):
    result = await spawn_subagent(
        {
            "objective": "do it",
            "output_format": "x",
            "boundaries": "y",
            "project": "delegata",
            "acceptance": ["ok"],
        },
        skip_critic=True,
    )
    assert result["error_class"] == "brief_too_vague"
    assert result["task_id"] is None


@pytest.mark.asyncio
async def test_spawn_writes_work_file_without_parent_chat(tmp_paths, monkeypatch):
    (tmp_paths / "agents" / "research-default.md").write_text(
        SAMPLE_AGENT_MD, encoding="utf-8"
    )

    async def fake_run(task_id=None, dry_run=False, force=False):
        return RunResult(
            status="completed",
            task_id=task_id,
            message="A useful summary with sources.",
        )

    monkeypatch.setattr("delegata.subagents.run_task", fake_run)
    result = await spawn_subagent(_brief(), skip_critic=True)
    assert result["status"] == "completed"
    assert "transcript" not in result
    task = find_task_by_id(result["task_id"])
    assert task is not None
    assert "Objective" in task.body
    assert "parent chat" not in task.body.lower()
    # Worker prompt isolation: task body is the brief, not the clone conversation
    assert "What's on my plate" not in task.body


@pytest.mark.asyncio
async def test_ephemeral_spec_round_trips(tmp_paths, monkeypatch):
    (tmp_paths / "agents" / "research-default.md").write_text(
        SAMPLE_AGENT_MD, encoding="utf-8"
    )
    monkeypatch.setattr(
        "delegata.subagents.run_task",
        AsyncMock(
            return_value=RunResult(
                status="completed", task_id="x", message="Done summary."
            )
        ),
    )
    spec = {
        "role": "One-off researcher",
        "preamble": "Be brief.",
        "runtime": "advisory",
        "output_contract": "Bullet list",
    }
    result = await spawn_subagent(
        _brief(ephemeral=spec, title="ephemeral-research-case"),
        skip_critic=True,
    )
    task_id = result.get("task_id")
    assert isinstance(task_id, str)
    task = find_task_by_id(task_id)
    assert task is not None
    ephemeral = task.frontmatter.ephemeral_spec
    assert ephemeral is not None
    assert ephemeral["role"] == "One-off researcher"
    from delegata.agents import profile_for_task

    profile = profile_for_task(task)
    assert profile.preamble == "Be brief."
    assert profile.runtime == "advisory"


@pytest.mark.asyncio
async def test_spawn_ops_blocked_without_approval(tmp_paths, monkeypatch):
    (tmp_paths / "policies" / "rules.yaml").write_text(
        "type_inference:\n  code: [fix]\n  knowledge: [research]\n  ops: [email, slack]\n"
        "default_type: knowledge\napproval:\n  required_types: [ops]\n"
        "  external_action_keywords: [email, slack]\n",
        encoding="utf-8",
    )
    called = []

    async def fake_run(*a, **k):
        called.append(True)
        return RunResult(status="completed", task_id="x", message="nope")

    monkeypatch.setattr("delegata.subagents.run_task", fake_run)
    result = await spawn_subagent(
        _brief(
            objective="Draft an email follow-up to the customer about billing",
            title="email-follow-up-draft",
        ),
        skip_critic=True,
    )
    assert result["status"] == "blocked"
    assert result["error_class"] == "policy_attempt"
    assert called == []


@pytest.mark.asyncio
async def test_retry_stops_at_two(tmp_paths, monkeypatch):
    (tmp_paths / "agents" / "research-default.md").write_text(
        SAMPLE_AGENT_MD, encoding="utf-8"
    )
    calls = []

    async def fake_run(task_id=None, dry_run=False, force=False):
        calls.append(force)
        return RunResult(status="completed", task_id=task_id, message="")

    monkeypatch.setattr("delegata.subagents.run_task", fake_run)
    result = await spawn_subagent(_brief(title="retry-cap-case"), skip_critic=True)
    # Empty summary fails every time; plateau guard stops when scores do not improve.
    assert 2 <= len(calls) <= 1 + MAX_FIX_RETRIES
    assert result["error_class"] in ("schema_invalid", "quality_fail")


@pytest.mark.asyncio
async def test_retry_stops_on_policy_attempt(tmp_paths, monkeypatch):
    (tmp_paths / "agents" / "research-default.md").write_text(
        SAMPLE_AGENT_MD, encoding="utf-8"
    )
    calls = []

    async def fake_run(task_id=None, dry_run=False, force=False):
        calls.append(True)
        return RunResult(
            status="blocked",
            task_id=task_id,
            message="Task has approval: required — run `delegata approve <id>` first",
        )

    monkeypatch.setattr("delegata.subagents.run_task", fake_run)
    # Force past the pre-run policy check by using a knowledge brief, then
    # make run_task report an approval block (e.g. race).
    result = await spawn_subagent(_brief(title="policy-retry-case"), skip_critic=True)
    assert result["error_class"] == "policy_attempt"
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_parallel_spawn_respects_max_concurrency(tmp_paths, monkeypatch):
    (tmp_paths / "agents" / "research-default.md").write_text(
        SAMPLE_AGENT_MD, encoding="utf-8"
    )
    current = 0
    max_seen = 0

    async def fake_run(task_id=None, dry_run=False, force=False):
        nonlocal current, max_seen
        current += 1
        max_seen = max(max_seen, current)
        await asyncio.sleep(0.05)
        current -= 1
        return RunResult(
            status="completed", task_id=task_id, message="Summary with sources."
        )

    monkeypatch.setattr("delegata.subagents.run_task", fake_run)
    briefs = [
        _brief(
            title=f"parallel-case-{i}", objective=f"Research topic number {i} in detail"
        )
        for i in range(6)
    ]
    await asyncio.gather(*[spawn_subagent(b, skip_critic=True) for b in briefs])
    assert max_seen <= MAX_CONCURRENT
    assert len(list_work_tasks()) == 6


def test_wait_for_subagents(tmp_paths):
    from delegata.subagents import wait_for_subagents
    from delegata.tasks import create_task_from_text

    task = create_task_from_text(
        "Research something interesting today",
        task_type="knowledge",
        title="wait-poll-task",
    )
    payload = wait_for_subagents([task.frontmatter.id, "missing-id"])
    ids = {row["task_id"]: row["status"] for row in payload["tasks"]}
    assert ids[task.frontmatter.id] == "queued"
    assert ids["missing-id"] == "missing"


def test_summary_from_log(tmp_path):
    from delegata.subagents import _summary_from_log

    path = tmp_path / "run.md"
    path.write_text("# Run\n\n## Summary\n\nHello world.\n\n## Error\n\nnone\n")
    assert _summary_from_log(path) == "Hello world."
    assert _summary_from_log(None) is None
    missing = tmp_path / "nope.md"
    assert _summary_from_log(missing) is None


@pytest.mark.asyncio
async def test_spawn_reads_files_changed_from_log(tmp_paths, monkeypatch):
    (tmp_paths / "agents" / "research-default.md").write_text(
        SAMPLE_AGENT_MD, encoding="utf-8"
    )

    async def fake_run(task_id=None, dry_run=False, force=False):
        from delegata.run import write_run_log
        from delegata.tasks import find_task_by_id

        assert isinstance(task_id, str)
        task = find_task_by_id(task_id)
        assert task is not None
        write_run_log(
            task,
            {
                "status": "completed",
                "summary": "Changed a file.",
                "error": None,
                "runId": "r1",
                "agentId": "a1",
                "files_changed": ["src/a.py"],
                "tokens_total": 10,
                "tokens_input": 4,
                "tokens_output": 6,
                "cost_usd": 0.01,
                "model": "x",
                "engine": "gemini",
            },
        )
        return RunResult(status="completed", task_id=task_id, message="Changed a file.")

    monkeypatch.setattr("delegata.subagents.run_task", fake_run)
    result = await spawn_subagent(_brief(title="files-changed-case"), skip_critic=True)
    assert result["files_changed"] == ["src/a.py"]
    assert result["summary"] == "Changed a file."


@pytest.mark.asyncio
async def test_spawn_appends_critic_feedback(tmp_paths, monkeypatch):
    """Layer A empty-summary failures retry; feedback section is for Layer B.

    With skip_critic=True this only exercises Layer A retries. Real critic
    feedback append is covered in test_critic_layer_b.py.
    """
    (tmp_paths / "agents" / "research-default.md").write_text(
        SAMPLE_AGENT_MD, encoding="utf-8"
    )
    calls = []

    async def fake_run(task_id=None, dry_run=False, force=False):
        calls.append(force)
        summary = "" if not force else "A useful summary with sources."
        return RunResult(status="completed", task_id=task_id, message=summary)

    monkeypatch.setattr("delegata.subagents.run_task", fake_run)
    result = await spawn_subagent(
        _brief(title="critic-feedback-case"), skip_critic=True
    )
    task_id = result.get("task_id")
    assert isinstance(task_id, str)
    task = find_task_by_id(task_id)
    assert task is not None
    # First attempt empty → Layer A fail → retry with force=True → pass.
    assert calls[0] is False
    assert True in calls
    assert result["status"] == "completed"
