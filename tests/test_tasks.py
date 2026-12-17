"""Tests for task CRUD, queueing, and triage (delegata/tasks.py)."""

from pathlib import Path

from delegata.daemon import runnable_queued_tasks
from delegata.markdown import read_task_file, write_task_file
from delegata.paths import PATHS
from delegata.policy import needs_approval_before_run
from delegata.tasks import (
    approve_task,
    capture_to_inbox,
    find_next_queued_task,
    find_task_by_id,
    list_work_tasks,
    reject_task,
    reopen_task,
    triage_inbox,
)
from tests.conftest import make_task, require


def write_work_task(task):
    path = PATHS.work / f"{task.frontmatter.id}.md"
    write_task_file(path, task.frontmatter, task.body)
    return path


def test_list_and_find(tmp_paths):
    write_work_task(make_task(task_id="task-a"))
    write_work_task(make_task(task_id="task-b"))

    tasks = list_work_tasks()
    assert {t.frontmatter.id for t in tasks} == {"task-a", "task-b"}
    assert require(find_task_by_id("task-a")).frontmatter.id == "task-a"
    assert find_task_by_id("missing") is None


def test_queue_priority_ordering(tmp_paths):
    write_work_task(make_task(task_id="task-low", priority="low"))
    write_work_task(make_task(task_id="task-high", priority="high"))
    write_work_task(make_task(task_id="task-normal", priority="normal"))

    next_task = require(find_next_queued_task())
    assert next_task.frontmatter.id == "task-high"


def test_queue_skips_non_queued_statuses(tmp_paths):
    write_work_task(make_task(task_id="task-review", status="review"))
    write_work_task(make_task(task_id="task-blocked", status="blocked"))
    write_work_task(make_task(task_id="task-done", status="done"))
    assert find_next_queued_task() is None

    write_work_task(make_task(task_id="task-queued", status="queued"))
    assert require(find_next_queued_task()).frontmatter.id == "task-queued"


def test_queue_respects_dependencies(tmp_paths):
    write_work_task(make_task(task_id="task-dep", status="queued", priority="low"))
    write_work_task(
        make_task(task_id="task-main", priority="high", depends_on=["task-dep"])
    )

    # High-priority task is not runnable until its dependency is done
    assert require(find_next_queued_task()).frontmatter.id == "task-dep"

    dep_path = PATHS.work / "task-dep.md"
    dep = read_task_file(dep_path)
    dep.frontmatter.status = "done"
    write_task_file(dep_path, dep.frontmatter, dep.body)

    assert require(find_next_queued_task()).frontmatter.id == "task-main"


def test_capture_to_inbox(tmp_paths):
    path = capture_to_inbox("Fix auth session expiry")
    assert Path(path).exists()
    assert Path(path).parent == PATHS.inbox

    content = Path(path).read_text()
    assert "status: inbox" in content
    assert "Fix auth session expiry" in content


REGISTRY_YAML = """\
projects:
  example-org:
    repo: {repo}
    default_agent: code-default
    aliases: [example, sample]
"""


def write_registry(tmp_paths, repo="/tmp"):
    (tmp_paths / "projects" / "registry.yaml").write_text(
        REGISTRY_YAML.format(repo=repo), encoding="utf-8"
    )


def test_capture_with_project_tag(tmp_paths):
    write_registry(tmp_paths)
    path = capture_to_inbox("[example] Fix workflow parser")
    content = Path(path).read_text()
    assert "project: example-org" in content
    # Tag itself removed from the captured text
    assert "[example]" not in content


def test_capture_with_unknown_tag(tmp_paths):
    write_registry(tmp_paths)
    path = capture_to_inbox("[nonexistent] Do something")
    content = Path(path).read_text()
    assert "project:" not in content


def test_triage_fills_repo_from_registry(tmp_paths):
    write_registry(tmp_paths, repo="/tmp/example-repo")
    capture_to_inbox("[example] Fix bug in workflow parser")
    triage_inbox()

    task = list_work_tasks()[0]
    assert task.frontmatter.project == "example-org"
    assert task.frontmatter.repo == "/tmp/example-repo"


def test_triage_promotes_inbox_to_work(tmp_paths):
    capture_to_inbox("Research best practices for task triage")
    moved = triage_inbox()

    assert moved == 1
    assert list(PATHS.inbox.glob("*.md")) == []

    tasks = list_work_tasks()
    assert len(tasks) == 1
    fm = tasks[0].frontmatter
    assert fm.status == "queued"
    assert fm.type == "knowledge"
    assert fm.agent == "research-default"
    assert fm.approval == "auto"


def test_triage_infers_ops_approval(tmp_paths):
    capture_to_inbox("Draft reply to the scheduling email")
    triage_inbox()

    task = list_work_tasks()[0]
    assert task.frontmatter.type == "ops"
    assert task.frontmatter.approval == "required"
    assert task.frontmatter.agent == "ops-default"


def test_triage_empty_inbox(tmp_paths):
    assert triage_inbox() == 0


def test_approve_task(tmp_paths):
    write_work_task(make_task(task_id="task-x", approval="required", status="review"))

    task = require(approve_task("task-x"))
    assert task.frontmatter.approval == "auto"
    assert task.frontmatter.gated is True
    assert task.frontmatter.status == "queued"

    # Persisted to disk
    reloaded = require(find_task_by_id("task-x"))
    assert reloaded.frontmatter.approval == "auto"
    assert reloaded.frontmatter.gated is True
    assert reloaded.frontmatter.status == "queued"


def test_approve_missing_task(tmp_paths):
    assert approve_task("missing") is None


def test_reject_restores_required_after_approve(tmp_paths):
    """Approve then Reject must not leave a gated task as approval: auto (#13)."""
    write_work_task(
        make_task(
            task_id="task-ops",
            task_type="ops",
            approval="required",
            title="Deploy the canary",
            body="deploy to production",
        )
    )
    require(approve_task("task-ops"))
    assert require(find_task_by_id("task-ops")).frontmatter.approval == "auto"
    assert require(find_task_by_id("task-ops")).frontmatter.gated is True

    rejected = require(reject_task("task-ops", "not yet"))
    assert rejected.frontmatter.status == "blocked"
    assert rejected.frontmatter.approval == "required"
    assert rejected.frontmatter.gated is True
    assert require(find_task_by_id("task-ops")).frontmatter.approval == "required"


def test_reject_keeps_auto_for_non_gated_tasks(tmp_paths):
    write_work_task(
        make_task(
            task_id="task-know",
            task_type="knowledge",
            approval="auto",
            title="Summarise the notes",
            body="research caching strategies",
        )
    )
    rejected = require(reject_task("task-know", "needs more detail"))
    assert rejected.frontmatter.status == "blocked"
    assert rejected.frontmatter.approval == "auto"
    assert rejected.frontmatter.gated is False


def test_reject_preserves_manual_required_without_approve(tmp_paths):
    """Explicit approval: required must not fall back to infer_approval on Reject."""
    write_work_task(
        make_task(
            task_id="task-manual",
            task_type="knowledge",
            approval="required",
            title="Review the brief carefully",
            body="summarise the research notes with no external actions",
        )
    )
    rejected = require(reject_task("task-manual", "not ready"))
    assert rejected.frontmatter.status == "blocked"
    assert rejected.frontmatter.approval == "required"
    assert rejected.frontmatter.gated is True
    assert require(find_task_by_id("task-manual")).frontmatter.approval == "required"


def test_approve_reject_reopen_requires_fresh_approval(tmp_paths):
    """Reject-then-Retry must not make a gated task runnable without Approve."""
    write_work_task(
        make_task(
            task_id="task-gate",
            task_type="ops",
            approval="required",
            title="Send the rollout mail",
            body="email the whole company",
            agent="ops-default",
        )
    )
    require(approve_task("task-gate"))
    require(reject_task("task-gate", "hold off"))
    reopened, error = reopen_task("task-gate")
    assert error is None
    assert reopened is not None
    assert reopened.frontmatter.status == "queued"
    assert reopened.frontmatter.approval == "required"
    assert needs_approval_before_run(reopened.frontmatter)
    assert runnable_queued_tasks(limit=10) == []


def test_manual_required_approve_reject_reopen_needs_fresh_approval(tmp_paths):
    """Knowledge + explicit required (no policy keywords) still re-gates after Approve."""
    write_work_task(
        make_task(
            task_id="task-manual-gate",
            task_type="knowledge",
            approval="required",
            title="Review the brief carefully",
            body="summarise the research notes with no external actions",
        )
    )
    require(approve_task("task-manual-gate"))
    approved = require(find_task_by_id("task-manual-gate"))
    assert approved.frontmatter.approval == "auto"
    assert approved.frontmatter.gated is True

    require(reject_task("task-manual-gate", "hold off"))
    reopened, error = reopen_task("task-manual-gate")
    assert error is None
    assert reopened is not None
    assert reopened.frontmatter.status == "queued"
    assert reopened.frontmatter.approval == "required"
    assert reopened.frontmatter.gated is True
    assert needs_approval_before_run(reopened.frontmatter)
    assert runnable_queued_tasks(limit=10) == []


def test_reject_reopen_auto_task_stays_runnable(tmp_paths):
    write_work_task(
        make_task(
            task_id="task-retry",
            task_type="knowledge",
            approval="auto",
            title="Draft a summary",
            body="summarise yesterday's notes",
        )
    )
    require(reject_task("task-retry", "too vague"))
    reopened, error = reopen_task("task-retry")
    assert error is None
    assert reopened is not None
    assert reopened.frontmatter.approval == "auto"
    assert not needs_approval_before_run(reopened.frontmatter)
    assert [t.frontmatter.id for t in runnable_queued_tasks(limit=10)] == ["task-retry"]


def test_reject_restores_required_for_external_action_keywords(tmp_paths):
    write_work_task(
        make_task(
            task_id="task-mail",
            task_type="knowledge",
            approval="required",
            title="Notify stakeholders",
            body="send email to the list",
        )
    )
    require(approve_task("task-mail"))
    assert require(find_task_by_id("task-mail")).frontmatter.approval == "auto"
    rejected = require(reject_task("task-mail", "wrong audience"))
    assert rejected.frontmatter.approval == "required"
