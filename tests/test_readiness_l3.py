"""Phase 5c (L3 Autonomous) acceptance tests: daemon, auto-done, adapters, briefing."""

import asyncio
import time
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from click.testing import CliRunner
from delegata import daemon as daemon_mod
from delegata import integrations as integrations_mod
from delegata import run as run_mod
from delegata.cli.main import main as cli_main
from delegata.daemon import (
    Daemon,
    auto_done_sweep,
    parse_interval,
    runnable_queued_tasks,
)
from delegata.integrations import dispatch_integrations
from delegata.markdown import read_task_file, write_task_file
from delegata.paths import PATHS
from delegata.tasks import capture_to_inbox, list_work_tasks, triage_inbox
from delegata.types import TaskStatus
from tests.conftest import make_task


def write_work_task(task):
    path = PATHS.work / f"{task.frontmatter.id}.md"
    write_task_file(path, task.frontmatter, task.body)
    return path


def ok_result():
    return {
        "status": "completed",
        "summary": "done",
        "error": None,
        "runId": "d-run",
        "agentId": "d-agent",
        "tokens_input": 1,
        "tokens_output": 1,
        "tokens_total": 2,
        "cost_usd": 0.0,
        "model": "m",
    }


def mock_engine():
    engine = MagicMock()
    engine.run = AsyncMock(return_value=ok_result())
    return engine


# --- 5c.1 daemon ---


def test_parse_interval():
    assert parse_interval("30s") == 30
    assert parse_interval("5m") == 300
    assert parse_interval("1h") == 3600
    assert parse_interval("45") == 45
    with pytest.raises(ValueError):
        parse_interval("soon")


def test_runnable_skips_approval_required(tmp_paths):
    write_work_task(make_task(task_id="task-auto", approval="auto"))
    write_work_task(make_task(task_id="task-gated", approval="required"))

    runnable = runnable_queued_tasks(limit=10)
    assert [t.frontmatter.id for t in runnable] == ["task-auto"]


@pytest.mark.asyncio
async def test_daemon_processes_queue_unattended(tmp_paths, sample_agent):
    """Daemon drains 10 queued tasks without intervention."""
    # Critic off so this readiness test stays about the queue, not Layer B.
    (tmp_paths / "policies" / "rules.yaml").write_text(
        "type_inference:\n  code: [bug]\n  knowledge: [research]\n  ops: [email]\n"
        "default_type: knowledge\napproval:\n  required_types: [ops]\n"
        "  external_action_keywords: []\n"
        "status_after_success:\n  done:\n    - type: knowledge\n      approval: auto\n"
        "auto_done:\n  - type: knowledge\n    approval: auto\n"
        "    complexity: [fast, ultra-fast]\n"
        'critic:\n  mode: "off"\n  max_daily_usd: 0.50\n  timeout_seconds: 60\n',
        encoding="utf-8",
    )
    for i in range(10):
        write_work_task(make_task(task_id=f"task-{i:02d}"))

    with patch.object(run_mod, "get_engine", return_value=mock_engine()):
        daemon = Daemon(interval=0.01, max_concurrent=2, max_cycles=15)
        await daemon.run()

    statuses = {t.frontmatter.id: t.frontmatter.status for t in list_work_tasks()}
    assert all(s == "done" for s in statuses.values()), statuses
    assert not daemon_mod.pid_file_path().exists()


@pytest.mark.asyncio
async def test_daemon_respects_approval_gate(tmp_paths, sample_agent):
    write_work_task(make_task(task_id="task-gated", approval="required"))

    with patch.object(run_mod, "get_engine", return_value=mock_engine()):
        daemon = Daemon(interval=0.01, max_concurrent=1, max_cycles=3)
        await daemon.run()

    task = list_work_tasks()[0]
    assert task.frontmatter.status == "queued"  # untouched until approved


@pytest.mark.asyncio
async def test_daemon_max_concurrent_honored(tmp_paths, sample_agent):
    for i in range(3):
        write_work_task(make_task(task_id=f"task-c{i}"))

    active = 0
    peak = 0

    async def tracked_run_task(task_id=None, *args, **kwargs):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.02)
        task = next(t for t in list_work_tasks() if t.frontmatter.id == task_id)
        task.frontmatter.status = "done"
        write_task_file(task.path, task.frontmatter, task.body)
        active -= 1
        return run_mod.RunResult(status="completed", task_id=task_id, message="ok")

    with patch.object(daemon_mod, "run_task", tracked_run_task):
        daemon = Daemon(interval=0.01, max_concurrent=2, max_cycles=5)
        await daemon.run()

    assert peak <= 2
    assert all(t.frontmatter.status == "done" for t in list_work_tasks())


@pytest.mark.asyncio
async def test_daemon_stops_cleanly_without_corruption(tmp_paths, sample_agent):
    task_path = write_work_task(make_task(task_id="task-stop"))

    daemon = Daemon(interval=10, max_concurrent=1, max_cycles=None)
    daemon.request_stop()  # stop before first cycle completes sleeping
    await daemon.run()

    # Task file still parses and pid file cleaned up
    task = read_task_file(task_path)
    assert task.frontmatter.id == "task-stop"
    assert not daemon_mod.pid_file_path().exists()


# --- 5c.2 auto-done ---


def test_auto_done_sweep_completes_safe_knowledge(tmp_paths, sample_agent):
    (tmp_paths / "policies" / "rules.yaml").write_text(
        "type_inference:\n  code: [bug]\n  knowledge: [research]\n  ops: [email]\n"
        "default_type: knowledge\napproval:\n  required_types: [ops]\n"
        "  external_action_keywords: []\n"
        "status_after_success:\n  done:\n    - type: knowledge\n      approval: auto\n"
        "auto_done:\n  - type: knowledge\n    approval: auto\n"
        "    complexity: [fast, ultra-fast]\n"
        "critic:\n  mode: unreviewed\n  max_daily_usd: 0.50\n  timeout_seconds: 60\n",
        encoding="utf-8",
    )
    write_work_task(
        make_task(
            task_id="task-k",
            status="review",
            approval="auto",
            title="Fix typo in doc",
            body="quick",
            critic_verdict="passed",
        )
    )

    completed = auto_done_sweep()
    assert completed == 1

    task = list_work_tasks()[0]
    assert task.frontmatter.status == "done"
    assert "Auto-done" in task.body


def test_auto_done_never_touches_ops_or_complex(tmp_paths, sample_agent):
    write_work_task(
        make_task(
            task_id="task-ops",
            task_type="ops",
            status="review",
            approval="auto",
            title="Fix typo",
            body="quick",
            agent="research-default",
        )
    )
    write_work_task(
        make_task(
            task_id="task-hard",
            status="review",
            approval="auto",
            title="Design architecture for scaling",
            body="complex work",
        )
    )

    assert auto_done_sweep() == 0
    statuses = {t.frontmatter.id: t.frontmatter.status for t in list_work_tasks()}
    assert statuses == {"task-ops": "review", "task-hard": "review"}


def test_auto_done_never_touches_local_runtime_code(tmp_paths, tmp_path):
    agent_md = (
        "## Role\n\nCode.\n\n## System preamble\n\nCode.\n\n"
        "## Runtime\n\nruntime: local\ncwd: ${task.repo}\nengine: claude\n\n"
        "## Output contract\n\nCode.\n"
    )
    (tmp_paths / "agents" / "code-default.md").write_text(agent_md, encoding="utf-8")
    write_work_task(
        make_task(
            task_id="task-code",
            task_type="code",
            status="review",
            approval="auto",
            agent="code-default",
            title="Fix typo",
            body="quick",
            repo=str(tmp_path),
        )
    )

    assert auto_done_sweep() == 0
    assert list_work_tasks()[0].frontmatter.status == "review"


# --- 5c.3 integration adapters ---

INTEGRATIONS_ENABLED = "slack-draft:\n  enabled: true\n"

# Layer B holds knowledge+auto at review+pending and defers integrations; these
# adapter tests exercise immediate dispatch, so keep the critic off.
CRITIC_OFF_RULES = (
    "type_inference:\n  code: [bug]\n  knowledge: [research]\n  ops: [email]\n"
    "default_type: knowledge\napproval:\n  required_types: [ops]\n"
    "  external_action_keywords: []\n"
    "status_after_success:\n  done:\n    - type: knowledge\n      approval: auto\n"
    "auto_done: []\n"
    'critic:\n  mode: "off"\n  max_daily_usd: 0.50\n  timeout_seconds: 60\n'
)


def test_adapter_disabled_by_default(tmp_paths):
    task = make_task(integrations=["slack-draft"], approval="auto")

    records = dispatch_integrations(task, "summary")
    assert records[0].status == "skipped"
    assert "disabled" in records[0].detail
    assert not (PATHS.drafts / "slack").exists()


def test_adapter_requires_cleared_approval(tmp_paths):
    (tmp_paths / "policies" / "integrations.yaml").write_text(
        INTEGRATIONS_ENABLED, encoding="utf-8"
    )
    task = make_task(integrations=["slack-draft"], approval="required")

    records = dispatch_integrations(task, "summary")
    assert records[0].status == "skipped"
    assert "approval" in records[0].detail


def test_adapter_delivers_draft_when_enabled_and_approved(tmp_paths):
    (tmp_paths / "policies" / "integrations.yaml").write_text(
        INTEGRATIONS_ENABLED, encoding="utf-8"
    )
    task = make_task(integrations=["slack-draft"], approval="auto")

    records = dispatch_integrations(task, "the message body")
    assert records[0].status == "delivered"

    drafts = list((PATHS.drafts / "slack").glob("*.md"))
    assert len(drafts) == 1
    assert "the message body" in drafts[0].read_text()


def test_unknown_adapter_reports_error(tmp_paths):
    task = make_task(integrations=["fax-machine"], approval="auto")
    records = dispatch_integrations(task, "summary")
    assert records[0].status == "error"


@pytest.mark.asyncio
async def test_integration_audit_trail_in_run_log(tmp_paths, sample_agent):
    (tmp_paths / "policies" / "rules.yaml").write_text(
        CRITIC_OFF_RULES, encoding="utf-8"
    )
    (tmp_paths / "policies" / "integrations.yaml").write_text(
        INTEGRATIONS_ENABLED, encoding="utf-8"
    )
    write_work_task(make_task(task_id="task-int", integrations=["slack-draft"]))

    with patch.object(run_mod, "get_engine", return_value=mock_engine()):
        result = await run_mod.run_task("task-int")

    assert result.status == "completed"
    assert result.log_path is not None
    log = result.log_path.read_text()
    assert "## Integrations" in log
    assert "slack-draft: delivered" in log


@pytest.mark.asyncio
async def test_integration_failure_blocks_task(tmp_paths, sample_agent, monkeypatch):
    (tmp_paths / "policies" / "rules.yaml").write_text(
        CRITIC_OFF_RULES, encoding="utf-8"
    )
    (tmp_paths / "policies" / "integrations.yaml").write_text(
        INTEGRATIONS_ENABLED, encoding="utf-8"
    )

    def explode(self, task, summary):
        raise RuntimeError("slack api down")

    monkeypatch.setattr(integrations_mod.SlackDraftAdapter, "deliver", explode)
    write_work_task(make_task(task_id="task-intfail", integrations=["slack-draft"]))

    with patch.object(run_mod, "get_engine", return_value=mock_engine()):
        result = await run_mod.run_task("task-intfail")

    assert result.status == "error"
    assert "slack-draft" in result.message

    task = list_work_tasks()[0]
    assert task.frontmatter.status == "blocked"
    assert task.frontmatter.last_error is not None
    assert "slack-draft" in task.frontmatter.last_error


# --- 5c.4 daily operations ---


def test_briefing_fast_on_100_tasks(tmp_paths):
    for i in range(100):
        statuses: list[TaskStatus] = ["queued", "review", "blocked", "done"]
        status = statuses[i % 4]
        write_work_task(make_task(task_id=f"task-{i:03d}", status=status))

    runner = CliRunner()
    start = time.monotonic()
    result = runner.invoke(cli_main, ["briefing"])
    elapsed = time.monotonic() - start

    assert result.exit_code == 0, result.output
    assert elapsed < 2.0
    assert "100 task(s)" in result.output


def test_briefing_shows_full_blocked_reason(tmp_paths):
    long_reason = (
        "Rejected: the draft omitted the risk section, used the wrong audience, "
        "and skipped the concrete next step the requester asked for in the brief"
    )
    assert len(long_reason) > 70
    write_work_task(
        make_task(
            task_id="task-long-reason",
            status="blocked",
            last_error=long_reason,
        )
    )

    runner = CliRunner()
    result = runner.invoke(cli_main, ["briefing"])
    assert result.exit_code == 0, result.output
    assert "Blocked:" in result.output
    assert "task-long-reason" in result.output
    assert long_reason in result.output


@pytest.mark.asyncio
async def test_day_simulation_captures_to_mostly_done(tmp_paths, sample_agent):
    """20 captures → triage → daemon: ≥80% reach done without intervention."""
    (tmp_paths / "policies" / "rules.yaml").write_text(
        "type_inference:\n  code: [bug]\n  knowledge: [research, summarize]\n"
        "  ops: [email, schedule, draft, checklist, weekly]\n"
        "default_type: knowledge\napproval:\n  required_types: [ops]\n"
        "  external_action_keywords: [email, send]\n"
        "status_after_success:\n  done:\n    - type: knowledge\n      approval: auto\n"
        "auto_done:\n  - type: knowledge\n    approval: auto\n"
        "    complexity: [fast, ultra-fast, balanced]\n"
        'critic:\n  mode: "off"\n  max_daily_usd: 0.50\n  timeout_seconds: 60\n',
        encoding="utf-8",
    )
    topics = [
        "Research caching strategies",
        "Summarize auth options",
        "Research database indexes",
        "Summarize queue systems",
        "Research feature flags",
        "Summarize testing pyramids",
        "Research API versioning",
        "Summarize retry patterns",
        "Research rate limiting",
        "Summarize logging practices",
        "Research config management",
        "Summarize deploy strategies",
        "Research schema migrations",
        "Summarize cache invalidation",
        "Research search ranking",
        "Summarize error budgets",
        "Research load shedding",
        # Ops tasks stay gated (approval: required)
        "Draft reply to the scheduling email",
        "Prepare weekly review checklist",
        "Schedule meeting with the vendor",
    ]
    for topic in topics:
        capture_to_inbox(topic)

    assert triage_inbox() == 20

    with patch.object(run_mod, "get_engine", return_value=mock_engine()):
        daemon = Daemon(interval=0.01, max_concurrent=3, max_cycles=15)
        await daemon.run()

    tasks = list_work_tasks()
    done = [t for t in tasks if t.frontmatter.status == "done"]
    gated = [t for t in tasks if t.frontmatter.approval == "required"]

    assert len(tasks) == 20
    assert len(done) >= 16  # ≥80% without intervention
    assert all(t.frontmatter.status == "queued" for t in gated)
