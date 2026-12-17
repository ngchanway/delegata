"""Tests for policy inference and pre-run blocking (delegata/policy.py)."""

from datetime import timedelta

from delegata.policy import (
    DEFAULT_REMINDER_AFTER_HOURS,
    DEFAULT_TIMEOUT_AFTER_HOURS,
    DEFAULT_TIMEOUT_FALLBACK,
    approval_waiting_policy,
    default_approval_for_type,
    infer_approval,
    infer_type_from_text,
    status_after_success,
    task_blocked_by_policy,
    validate_policy_rules,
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


def test_approval_waiting_policy_defaults():
    policy = approval_waiting_policy({"approval": {}})
    assert policy.reminder_after == timedelta(hours=DEFAULT_REMINDER_AFTER_HOURS)
    assert policy.timeout_after == timedelta(hours=DEFAULT_TIMEOUT_AFTER_HOURS)
    assert policy.fallback == DEFAULT_TIMEOUT_FALLBACK


def test_approval_waiting_policy_can_disable_steps():
    policy = approval_waiting_policy(
        {
            "approval": {
                "reminder_after_hours": 0,
                "timeout_after_hours": False,
                "timeout_fallback": "stay_blocked",
            }
        }
    )
    assert policy.reminder_after is None and policy.timeout_after is None
    assert policy.fallback == "stay_blocked"


def test_approval_waiting_policy_unknown_fallback_stays_blocked():
    policy = approval_waiting_policy({"approval": {"timeout_fallback": "auto_approve"}})
    assert policy.fallback == "stay_blocked"


def test_policy_validate_accepts_timeout_settings(tmp_paths):
    (tmp_paths / "policies" / "rules.yaml").write_text(
        """
type_inference:
  code: [bug]
  knowledge: [research]
  ops: [email]
default_type: knowledge
approval:
  required_types: [ops]
  external_action_keywords: [send]
  reminder_after_hours: 2
  timeout_after_hours: 12
  timeout_fallback: stay_blocked
status_after_success:
  done:
    - type: knowledge
      approval: auto
auto_done: []
""",
        encoding="utf-8",
    )
    assert validate_policy_rules() == []


def test_policy_validate_rejects_bad_timeout_settings(tmp_paths):
    (tmp_paths / "policies" / "rules.yaml").write_text(
        """
type_inference:
  code: [bug]
  knowledge: [research]
  ops: [email]
default_type: knowledge
approval:
  required_types: [ops]
  external_action_keywords: [send]
  reminder_after_hours: 24
  timeout_after_hours: 4
  timeout_fallback: auto_approve
status_after_success:
  done:
    - type: knowledge
      approval: auto
auto_done: []
""",
        encoding="utf-8",
    )
    problems = validate_policy_rules()
    assert any("reminder_after_hours must be less than" in p for p in problems)
    assert any("timeout_fallback must be one of" in p for p in problems)


def test_policy_validate_rejects_negative_and_non_numeric_hours(tmp_paths):
    (tmp_paths / "policies" / "rules.yaml").write_text(
        """
type_inference:
  code: [bug]
  knowledge: [research]
  ops: [email]
default_type: knowledge
approval:
  required_types: [ops]
  external_action_keywords: [send]
  reminder_after_hours: -1
  timeout_after_hours: soon
status_after_success:
  done:
    - type: knowledge
      approval: auto
auto_done: []
""",
        encoding="utf-8",
    )
    problems = validate_policy_rules()
    assert any("reminder_after_hours must be >= 0" in p for p in problems)
    assert any(
        "timeout_after_hours must be a non-negative number" in p for p in problems
    )
