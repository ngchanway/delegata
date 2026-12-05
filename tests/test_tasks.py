"""Tests for task CRUD, queueing, and triage (delegata/tasks.py)."""

from pathlib import Path

from delegata.markdown import read_task_file, write_task_file
from delegata.paths import PATHS
from delegata.tasks import (
    approve_task,
    capture_to_inbox,
    find_next_queued_task,
    find_task_by_id,
    list_work_tasks,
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
    assert task.frontmatter.status == "queued"

    # Persisted to disk
    reloaded = require(find_task_by_id("task-x"))
    assert reloaded.frontmatter.approval == "auto"
    assert reloaded.frontmatter.status == "queued"


def test_approve_missing_task(tmp_paths):
    assert approve_task("missing") is None
