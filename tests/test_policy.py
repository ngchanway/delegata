"""Tests for policy inference and pre-run blocking (delegata/policy.py)."""

from delegata.policy import (
    default_approval_for_type,
    infer_approval,
    infer_type_from_text,
    status_after_success,
    task_blocked_by_policy,
)
from tests.conftest import make_task


def test_default_approval_for_type():
    assert default_approval_for_type("ops") == "required"
    assert default_approval_for_type("code") == "auto"
    assert default_approval_for_type("knowledge") == "auto"


def test_infer_type_code():
    assert infer_type_from_text("Fix bug in the python repo") == "code"
    assert infer_type_from_text("Refactor the auth module") == "code"
    assert infer_type_from_text("Open a pull request") == "code"


def test_infer_type_knowledge():
    assert infer_type_from_text("Research best practices for caching") == "knowledge"
    assert infer_type_from_text("Summarize the quarterly report") == "knowledge"
    # Default when nothing matches
    assert infer_type_from_text("hello world") == "knowledge"


def test_infer_type_ops():
    assert infer_type_from_text("Draft reply about the meeting schedule") == "ops"
    assert infer_type_from_text("Prepare weekly review checklist") == "ops"


def test_infer_approval():
    # Ops always requires approval
    assert infer_approval("ops", "prepare checklist") == "required"
    # External-action keywords require approval regardless of type
    assert infer_approval("knowledge", "send the summary via email") == "required"
    assert infer_approval("code", "deploy to production") == "required"
    # Safe tasks are auto
    assert infer_approval("knowledge", "research caching strategies") == "auto"
    assert infer_approval("code", "refactor internals") == "auto"


def test_blocked_when_approval_required():
    task = make_task(approval="required")
    reason = task_blocked_by_policy(task, [task])
    assert reason is not None
    assert "approval" in reason.lower()


def test_blocked_when_code_task_missing_repo():
    task = make_task(task_type="code", agent="code-default")
    reason = task_blocked_by_policy(task, [task])
    assert reason is not None
    assert "repo" in reason.lower()


def test_code_task_with_repo_not_blocked():
    task = make_task(task_type="code", agent="code-default", repo="/tmp/repo")
    assert task_blocked_by_policy(task, [task]) is None


def test_blocked_on_missing_dependency():
    task = make_task(depends_on=["nonexistent-dep"])
    reason = task_blocked_by_policy(task, [task])
    assert reason is not None
    assert "nonexistent-dep" in reason


def test_blocked_on_incomplete_dependency():
    dep = make_task(task_id="dep-task", status="queued")
    task = make_task(depends_on=["dep-task"])
    reason = task_blocked_by_policy(task, [task, dep])
    assert reason is not None
    assert "dep-task" in reason


def test_blocked_on_blocked_dependency():
    dep = make_task(task_id="dep-task", status="blocked")
    task = make_task(depends_on=["dep-task"])
    reason = task_blocked_by_policy(task, [task, dep])
    assert reason is not None
    assert "failed/blocked" in reason


def test_not_blocked_when_dependency_done():
    dep = make_task(task_id="dep-task", status="done")
    task = make_task(depends_on=["dep-task"])
    assert task_blocked_by_policy(task, [task, dep]) is None


def test_status_after_success():
    # Auto-approved knowledge output is safe for done per delegation policy
    assert status_after_success("auto", "knowledge") == "done"
    # Code and ops always go to review
    assert status_after_success("auto", "code") == "review"
    assert status_after_success("auto", "ops") == "review"
    assert status_after_success("required", "knowledge") == "review"
    # Without a task type, stay conservative
    assert status_after_success("auto") == "review"
