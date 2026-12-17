"""Layer B production critic (#21): policy, CriticSpec, fail-safe, status lifecycle."""

from __future__ import annotations

import asyncio
import json
import math
import time
from pathlib import Path
from unittest.mock import patch

import pytest
from delegata.daemon import apply_pending_critics, auto_done_sweep
from delegata.eval import (
    CRITIC_UNAVAILABLE,
    CostTracker,
    CriticSpendCorrupt,
    EvalVerdict,
    apply_critic_outcome,
    claim_for_critic,
    evaluate_run,
    evaluate_with_critic,
    grading_stale_after_seconds,
    load_daily_critic_spend,
    parse_critic_json,
    record_daily_critic_spend,
    reserve_daily_critic_spend,
    resolve_critic_spec,
)
from delegata.markdown import write_task_file
from delegata.paths import PATHS
from delegata.policy import (
    critic_policy,
    layer_b_required,
    validate_policy_rules,
    would_skip_human_review,
)
from delegata.run import RunResult
from delegata.subagents import spawn_subagent
from delegata.tasks import find_task_by_id, list_work_tasks, reject_task, reopen_task
from tests.conftest import SAMPLE_AGENT_MD, make_task, require

CRITIC_MD = """\
## Role

Critic.

## When to use

- Layer B

## System preamble

Return JSON only.

## Runtime

```yaml
runtime: advisory
cwd: ${DELEGATA_ROOT}
model: gemini-3.1-flash-lite
engine: gemini
```

## Output contract

JSON
"""

MIN_RULES = """\
type_inference:
  code: [bug]
  knowledge: [research]
  ops: [email]
default_type: knowledge
approval:
  required_types: [ops]
  external_action_keywords: [send]
status_after_success:
  done:
    - type: knowledge
      approval: auto
auto_done:
  - type: knowledge
    approval: auto
    complexity: [fast, ultra-fast]
"""


def _write_rules(tmp_paths: Path, critic_block: str) -> None:
    (tmp_paths / "policies" / "rules.yaml").write_text(
        MIN_RULES + critic_block, encoding="utf-8"
    )


def _write_critic_profile(tmp_paths: Path, text: str = CRITIC_MD) -> None:
    (tmp_paths / "agents" / "critic.md").write_text(text, encoding="utf-8")


def _brief(**kwargs):
    base = {
        "objective": "Research best practices for task triage systems",
        "output_format": "short memo",
        "boundaries": "Stay in-repo. No external messages.",
        "project": "delegata",
        "acceptance": ["Has a summary", "Names sources"],
        "title": kwargs.pop("title", "layer-b-case"),
        "agent": "research-default",
        "type": "knowledge",
    }
    base.update(kwargs)
    return base


# --- resolve_critic_spec ---


def test_resolve_critic_spec_accepts_pinned_id(tmp_paths):
    _write_critic_profile(tmp_paths)
    spec = resolve_critic_spec()
    assert spec.engine == "gemini"
    assert spec.model_id == "gemini-3.1-flash-lite"


def test_resolve_critic_spec_rejects_alias(tmp_paths):
    _write_critic_profile(
        tmp_paths,
        CRITIC_MD.replace("gemini-3.1-flash-lite", "sonnet").replace(
            "engine: gemini", "engine: claude"
        ),
    )
    with pytest.raises(ValueError, match="alias"):
        resolve_critic_spec()


def test_resolve_critic_spec_rejects_unknown_id(tmp_paths):
    _write_critic_profile(
        tmp_paths, CRITIC_MD.replace("gemini-3.1-flash-lite", "not-a-real-model")
    )
    with pytest.raises(ValueError, match="not a known"):
        resolve_critic_spec()


def test_resolve_critic_spec_rejects_retired_id(tmp_paths):
    _write_critic_profile(
        tmp_paths,
        CRITIC_MD.replace("gemini-3.1-flash-lite", "gemini-2.5-pro"),
    )
    with pytest.raises(ValueError, match="retired"):
        resolve_critic_spec()


def test_resolve_critic_spec_rejects_engine_mismatch(tmp_paths):
    _write_critic_profile(
        tmp_paths, CRITIC_MD.replace("engine: gemini", "engine: claude")
    )
    with pytest.raises(ValueError, match="does not match"):
        resolve_critic_spec()


# --- validate_policy_rules critic block ---


def test_validate_policy_accepts_critic_defaults(tmp_paths):
    _write_rules(
        tmp_paths,
        "critic:\n  mode: unreviewed\n  max_daily_usd: 0.50\n  timeout_seconds: 60\n",
    )
    assert validate_policy_rules() == []


@pytest.mark.parametrize(
    "block,needle",
    [
        ("critic:\n  mode: sometimes\n", "critic.mode"),
        ("critic:\n  mode: unreviewed\n  max_daily_usd: -1\n", "max_daily_usd"),
        ("critic:\n  mode: unreviewed\n  max_daily_usd: .inf\n", "max_daily_usd"),
        ("critic:\n  mode: unreviewed\n  timeout_seconds: 0\n", "timeout_seconds"),
        ("critic:\n  mode: unreviewed\n  timeout_seconds: -5\n", "timeout_seconds"),
        ("critic:\n  mode: unreviewed\n  timeout_seconds: soon\n", "timeout_seconds"),
    ],
)
def test_validate_policy_rejects_bad_critic_fields(tmp_paths, block, needle):
    _write_rules(tmp_paths, block)
    problems = validate_policy_rules()
    assert any(needle in p for p in problems), problems


def test_critic_mode_off_yaml_boolean_coerced(tmp_paths):
    """Bare YAML `off` loads as False; critic_policy must treat it as mode off."""
    _write_rules(
        tmp_paths,
        "critic:\n  mode: off\n  max_daily_usd: 0.50\n  timeout_seconds: 60\n",
    )
    assert critic_policy().mode == "off"
    assert layer_b_required(make_task().frontmatter, complexity="fast") is False


# --- mode decision table ---


@pytest.mark.parametrize(
    "mode,task_type,approval,complexity,expected",
    [
        ("off", "knowledge", "auto", "fast", False),
        ("off", "ops", "required", "fast", False),
        ("unreviewed", "knowledge", "auto", "fast", True),
        ("unreviewed", "knowledge", "auto", "flagship", True),  # status_after_success
        ("unreviewed", "knowledge", "required", "fast", False),
        ("unreviewed", "ops", "auto", "fast", False),
        ("unreviewed", "code", "auto", "fast", False),
        ("always", "knowledge", "auto", "fast", True),
        ("always", "ops", "required", "fast", True),
        ("always", "code", "auto", "fast", True),
    ],
)
def test_layer_b_required_decision_table(
    tmp_paths, mode, task_type, approval, complexity, expected
):
    # Quote mode so YAML 1.1 does not coerce bare `off` to False.
    _write_rules(
        tmp_paths,
        f'critic:\n  mode: "{mode}"\n  max_daily_usd: 0.50\n  timeout_seconds: 60\n',
    )
    task = make_task(task_type=task_type, approval=approval).frontmatter
    assert layer_b_required(task, complexity=complexity) is expected
    if mode == "unreviewed":
        assert would_skip_human_review(task, complexity=complexity) is expected


def test_critic_policy_defaults(tmp_paths):
    # No rules file → DEFAULT_RULES
    policy = critic_policy()
    assert policy.mode == "unreviewed"
    assert policy.max_daily_usd == 0.50
    assert policy.timeout_seconds == 60.0


# --- parse_critic_json / fail-safe ---


def test_parse_critic_rejects_string_pass_false():
    verdict = parse_critic_json(
        '{"pass": "false", "scores": {}, "failures": [], "feedback": "x"}'
    )
    assert verdict.passed is False
    assert verdict.error_class == CRITIC_UNAVAILABLE


def test_parse_critic_rejects_json_list():
    verdict = parse_critic_json("[true]")
    assert verdict.passed is False
    assert verdict.error_class == CRITIC_UNAVAILABLE


def test_parse_critic_rejects_non_numeric_score():
    verdict = parse_critic_json(
        '{"pass": true, "scores": {"overall": "high"}, "failures": [], "feedback": ""}'
    )
    assert verdict.passed is False
    assert verdict.error_class == CRITIC_UNAVAILABLE


def test_parse_critic_rejects_bool_nan_inf_scores():
    for payload in (
        '{"pass": true, "scores": {"overall": true}, "failures": [], "feedback": ""}',
        '{"pass": true, "scores": {"overall": NaN}, "failures": [], "feedback": ""}',
        '{"pass": true, "scores": {"overall": Infinity}, "failures": [], "feedback": ""}',
        '{"pass": true, "scores": {"overall": -Infinity}, "failures": [], "feedback": ""}',
    ):
        verdict = parse_critic_json(payload)
        assert verdict.passed is False
        assert verdict.error_class == CRITIC_UNAVAILABLE
        assert all(math.isfinite(v) for v in verdict.scores.values())


@pytest.mark.asyncio
async def test_evaluate_with_critic_none_complete_fn_fails_closed(tmp_paths):
    _write_critic_profile(tmp_paths)
    task = make_task()
    verdict = await evaluate_with_critic(
        task,
        {"status": "completed", "summary": "ok"},
        complete_fn=None,
        session_id="t",
        trace=False,
    )
    assert verdict.passed is False
    assert verdict.error_class == CRITIC_UNAVAILABLE
    assert verdict.skipped_reason == "missing_complete_fn"


@pytest.mark.asyncio
async def test_evaluate_with_critic_timeout(tmp_paths):
    """Blocking SDK-style work (time.sleep via to_thread) must still time out.

    ``asyncio.wait_for`` alone cannot interrupt a sync SDK call on the event
    loop; engines offload via ``asyncio.to_thread``. This fake mirrors that.
    """

    async def blocking_like_sdk(**_kwargs):
        def hang() -> None:
            time.sleep(5.0)
            raise AssertionError("should have timed out")

        return await asyncio.to_thread(hang)

    task = make_task()
    started = time.perf_counter()
    verdict = await evaluate_with_critic(
        task,
        {"status": "completed", "summary": "ok"},
        complete_fn=blocking_like_sdk,
        model="gemini-3.1-flash-lite",
        engine="gemini",
        timeout_seconds=0.05,
        session_id="t",
        trace=False,
    )
    elapsed = time.perf_counter() - started
    assert verdict.passed is False
    assert verdict.error_class == CRITIC_UNAVAILABLE
    assert verdict.skipped_reason == "timeout"
    assert elapsed < 2.0


@pytest.mark.asyncio
async def test_evaluate_with_critic_exception(tmp_paths):
    async def boom(**_kwargs):
        raise RuntimeError("provider down")

    task = make_task()
    verdict = await evaluate_with_critic(
        task,
        {"status": "completed", "summary": "ok"},
        complete_fn=boom,
        model="gemini-3.1-flash-lite",
        engine="gemini",
        session_id="t",
        trace=False,
    )
    assert verdict.passed is False
    assert verdict.error_class == CRITIC_UNAVAILABLE
    assert verdict.skipped_reason == "exception"


@pytest.mark.asyncio
async def test_evaluate_with_critic_daily_cap(tmp_paths, isolated_home):
    record_daily_critic_spend(0.50)
    assert load_daily_critic_spend() >= 0.50

    called = False

    async def complete_fn(**_kwargs):
        nonlocal called
        called = True
        raise AssertionError("should not call")

    _write_rules(
        tmp_paths,
        "critic:\n  mode: always\n  max_daily_usd: 0.50\n  timeout_seconds: 60\n",
    )
    task = make_task()
    verdict = await evaluate_with_critic(
        task,
        {"status": "completed", "summary": "ok"},
        complete_fn=complete_fn,
        model="gemini-3.1-flash-lite",
        engine="gemini",
        enforce_daily_cap=True,
        session_id="t",
        trace=False,
    )
    assert called is False
    assert verdict.passed is False
    assert verdict.error_class == CRITIC_UNAVAILABLE
    assert verdict.skipped_reason == "daily_cap"
    spend_path = PATHS.home / "critic-daily-spend.json"
    assert spend_path.exists()
    assert spend_path.stat().st_mode & 0o777 == 0o600


@pytest.mark.asyncio
async def test_gemini_cost_pricing_and_model_id_stored(tmp_paths):
    from delegata.engines.models import calculate_cost
    from delegata.engines.tool_loop import AssistantTurn

    async def complete_fn(**kwargs):
        assert kwargs["model"] == "gemini-3.1-flash-lite"
        assert kwargs["temperature"] == 0
        assert kwargs["response_json"] is True
        return AssistantTurn(
            text='{"pass": true, "scores": {"overall": 1.0}, '
            '"failures": [], "feedback": "ok"}',
            tokens_input=100_000,
            tokens_output=50_000,
        )

    expected = calculate_cost("gemini-3.1-flash-lite", 100_000, 50_000, engine="gemini")
    # Must not equal Claude Sonnet pricing for the same tokens.
    sonnetish = calculate_cost("composer-2", 100_000, 50_000)
    assert expected != sonnetish

    tracker = CostTracker(max_cost_usd=1.0, engine="gemini")
    verdict = await evaluate_with_critic(
        make_task(),
        {"status": "completed", "summary": "ok"},
        complete_fn=complete_fn,
        model="gemini-3.1-flash-lite",
        engine="gemini",
        cost_tracker=tracker,
        session_id="t",
        trace=False,
    )
    assert verdict.passed is True
    assert verdict.model == "gemini-3.1-flash-lite"
    assert verdict.engine == "gemini"
    assert verdict.cost_usd == expected


# --- spawn / daemon integration ---


def _fake_run_hold_for_critic(message: str = "A useful summary with sources."):
    """Simulate run_task holding knowledge+auto at review+pending for Layer B."""

    async def fake_run(
        task_id: str | None = None, dry_run: bool = False, force: bool = False
    ):
        assert isinstance(task_id, str)
        task = require(find_task_by_id(task_id))
        task.frontmatter.status = "review"
        task.frontmatter.critic_verdict = "pending"
        write_task_file(task.path, task.frontmatter, task.body)
        return RunResult(status="completed", task_id=task_id, message=message)

    return fake_run


@pytest.mark.asyncio
async def test_spawn_unreviewed_failing_critic_ends_in_review(tmp_paths, monkeypatch):
    _write_rules(
        tmp_paths,
        "critic:\n  mode: unreviewed\n  max_daily_usd: 1.0\n  timeout_seconds: 60\n",
    )
    _write_critic_profile(tmp_paths)
    (tmp_paths / "agents" / "research-default.md").write_text(
        SAMPLE_AGENT_MD, encoding="utf-8"
    )

    async def fail_critic(**_kwargs):
        from delegata.engines.tool_loop import AssistantTurn

        return AssistantTurn(
            text='{"pass": false, "scores": {"overall": 0.1}, '
            '"failures": ["weak"], "feedback": "Add sources"}'
        )

    monkeypatch.setattr("delegata.subagents.run_task", _fake_run_hold_for_critic())
    result = await spawn_subagent(
        _brief(title="fail-critic-case"),
        critic_complete_fn=fail_critic,
        skip_critic=False,
    )
    task = require(find_task_by_id(require(result.get("task_id"))))
    assert task.frontmatter.status == "review"
    assert task.frontmatter.critic_verdict == "failed"
    assert "Critic feedback" in task.body


@pytest.mark.asyncio
async def test_spawn_unreviewed_unavailable_critic_ends_in_review(
    tmp_paths, monkeypatch
):
    _write_rules(
        tmp_paths,
        "critic:\n  mode: unreviewed\n  max_daily_usd: 1.0\n  timeout_seconds: 60\n",
    )
    (tmp_paths / "agents" / "research-default.md").write_text(
        SAMPLE_AGENT_MD, encoding="utf-8"
    )

    monkeypatch.setattr("delegata.subagents.run_task", _fake_run_hold_for_critic())
    result = await spawn_subagent(
        _brief(title="unavailable-critic-case"),
        critic_complete_fn=None,
        skip_critic=False,
    )
    task = require(find_task_by_id(require(result.get("task_id"))))
    assert result["error_class"] == CRITIC_UNAVAILABLE
    assert task.frontmatter.status == "review"
    assert task.frontmatter.critic_verdict == "unavailable"


@pytest.mark.asyncio
async def test_spawn_appends_real_critic_feedback(tmp_paths, monkeypatch):
    _write_rules(
        tmp_paths,
        "critic:\n  mode: unreviewed\n  max_daily_usd: 1.0\n  timeout_seconds: 60\n",
    )
    (tmp_paths / "agents" / "research-default.md").write_text(
        SAMPLE_AGENT_MD, encoding="utf-8"
    )

    async def fake_run(
        task_id: str | None = None, dry_run: bool = False, force: bool = False
    ):
        assert isinstance(task_id, str)
        task = require(find_task_by_id(task_id))
        task.frontmatter.status = "review"
        task.frontmatter.critic_verdict = "pending"
        write_task_file(task.path, task.frontmatter, task.body)
        return RunResult(
            status="completed",
            task_id=task_id,
            message="A useful summary with sources.",
        )

    async def critic(**_kwargs):
        from delegata.engines.tool_loop import AssistantTurn

        return AssistantTurn(
            text='{"pass": false, "scores": {"overall": 0.2}, '
            '"failures": ["thin"], "feedback": "Cite two sources"}'
        )

    monkeypatch.setattr("delegata.subagents.run_task", fake_run)
    result = await spawn_subagent(
        _brief(title="critic-feedback-case"),
        critic_complete_fn=critic,
        skip_critic=False,
    )
    task = require(find_task_by_id(require(result.get("task_id"))))
    assert "Critic feedback" in task.body
    assert "Cite two sources" in task.body
    assert task.frontmatter.status == "review"
    assert task.frontmatter.critic_verdict == "failed"


@pytest.mark.asyncio
async def test_spawn_skips_layer_b_when_human_review_already_required(
    tmp_paths, monkeypatch
):
    """unreviewed mode skips Layer B for tasks that already go to human review."""
    _write_rules(
        tmp_paths,
        "critic:\n  mode: unreviewed\n  max_daily_usd: 1.0\n  timeout_seconds: 60\n",
    )
    (tmp_paths / "agents" / "research-default.md").write_text(
        SAMPLE_AGENT_MD, encoding="utf-8"
    )
    called = []

    async def should_not_run(**_kwargs):
        called.append(True)
        raise AssertionError("Layer B must be skipped")

    monkeypatch.setattr(
        "delegata.subagents.run_task",
        _fake_run_hold_for_critic("Summary with sources."),
    )
    # Approval-required knowledge tasks already route to human review.
    from delegata.tasks import create_task_from_text

    task = create_task_from_text(
        "Research best practices for task triage systems",
        task_type="knowledge",
        title="approval-skip-case",
        acceptance=["Has a summary"],
        body="## Objective\n\nResearch best practices for task triage systems\n",
    )
    task.frontmatter.approval = "required"
    write_task_file(task.path, task.frontmatter, task.body)

    assert layer_b_required(task.frontmatter, complexity="fast") is False
    result = await spawn_subagent(
        _brief(title="knowledge-auto-would-run"),
        critic_complete_fn=should_not_run,
        skip_critic=True,
    )
    assert called == []
    assert result["status"] == "completed"


@pytest.mark.asyncio
async def test_spawn_passing_critic_promotes_to_done(tmp_paths, monkeypatch):
    _write_rules(
        tmp_paths,
        "critic:\n  mode: unreviewed\n  max_daily_usd: 1.0\n  timeout_seconds: 60\n",
    )
    (tmp_paths / "agents" / "research-default.md").write_text(
        SAMPLE_AGENT_MD, encoding="utf-8"
    )

    async def pass_critic(**_kwargs):
        from delegata.engines.tool_loop import AssistantTurn

        return AssistantTurn(
            text='{"pass": true, "scores": {"overall": 1.0}, '
            '"failures": [], "feedback": "ok"}'
        )

    monkeypatch.setattr("delegata.subagents.run_task", _fake_run_hold_for_critic())
    result = await spawn_subagent(
        _brief(title="pass-critic-case"),
        critic_complete_fn=pass_critic,
        skip_critic=False,
    )
    task = require(find_task_by_id(require(result.get("task_id"))))
    assert task.frontmatter.critic_verdict == "passed"
    assert task.frontmatter.status == "done"


def test_auto_done_sweep_respects_required_critic(tmp_paths, sample_agent):
    _write_rules(
        tmp_paths,
        "critic:\n  mode: unreviewed\n  max_daily_usd: 1.0\n  timeout_seconds: 60\n",
    )
    pending = make_task(
        task_id="task-pending",
        status="review",
        approval="auto",
        title="Fix typo in doc",
        body="quick",
        critic_verdict="pending",
    )
    failed = make_task(
        task_id="task-failed",
        status="review",
        approval="auto",
        title="Fix typo in readme",
        body="quick",
        critic_verdict="failed",
    )
    passed = make_task(
        task_id="task-passed",
        status="review",
        approval="auto",
        title="Fix typo in guide",
        body="quick",
        critic_verdict="passed",
    )
    for task in (pending, failed, passed):
        write_task_file(
            PATHS.work / f"{task.frontmatter.id}.md", task.frontmatter, task.body
        )

    completed = auto_done_sweep()
    assert completed == 1
    statuses = {t.frontmatter.id: t.frontmatter.status for t in list_work_tasks()}
    assert statuses["task-pending"] == "review"
    assert statuses["task-failed"] == "review"
    assert statuses["task-passed"] == "done"


@pytest.mark.asyncio
async def test_daemon_pending_critic_unavailable_stays_review(tmp_paths, sample_agent):
    from delegata.run import write_run_log

    _write_rules(
        tmp_paths,
        "critic:\n  mode: unreviewed\n  max_daily_usd: 1.0\n  timeout_seconds: 60\n",
    )
    task = make_task(
        task_id="task-daemon-crit",
        status="review",
        approval="auto",
        title="Fix typo in doc",
        body="quick",
        critic_verdict="pending",
        acceptance=["Has summary"],
    )
    write_task_file(
        PATHS.work / f"{task.frontmatter.id}.md", task.frontmatter, task.body
    )
    # Non-empty summary so Layer A passes; unavailable comes from missing complete_fn.
    write_run_log(
        task,
        {
            "status": "completed",
            "summary": "A useful summary with sources.",
            "error": None,
            "runId": "daemon-crit-run",
            "agentId": "daemon",
            "engine": "gemini",
            "files_changed": [],
            "tokens_input": 1,
            "tokens_output": 1,
            "tokens_total": 2,
            "cost_usd": 0.0,
            "model": "m",
        },
    )

    # No complete_fn available (resolve will fail without a usable engine).
    applied = await apply_pending_critics(["task-daemon-crit"])
    assert applied == 1
    refreshed = require(find_task_by_id("task-daemon-crit"))
    assert refreshed.frontmatter.status == "review"
    assert refreshed.frontmatter.critic_verdict == "unavailable"
    assert auto_done_sweep() == 0


@pytest.mark.asyncio
async def test_confidential_critic_feedback_redacted(tmp_paths, monkeypatch):
    from delegata.engines.tool_loop import AssistantTurn
    from delegata.traces import list_spans

    _write_critic_profile(tmp_paths)
    monkeypatch.setattr("delegata.eval._task_is_confidential", lambda _task: True)

    async def complete_fn(**_kwargs):
        return AssistantTurn(
            text='{"pass": false, "scores": {"overall": 0.0}, '
            '"failures": ["secret"], "feedback": "client password=hunter2"}'
        )

    task = make_task(project="client-alpha")
    verdict = await evaluate_with_critic(
        task,
        {"status": "completed", "summary": "ok"},
        complete_fn=complete_fn,
        model="gemini-3.1-flash-lite",
        engine="gemini",
        session_id="conf-crit",
        trace=True,
    )
    assert verdict.feedback == "[redacted: confidential task]"
    spans = list_spans(session_id="conf-crit")
    critic_spans = [s for s in spans if s.kind == "critic"]
    assert critic_spans
    assert "hunter2" not in critic_spans[0].detail
    assert "redacted" in critic_spans[0].detail


# --- review follow-ups: stale writes, spend ledger, daemon isolation ---


def test_corrupt_spend_ledger_fails_closed(tmp_paths, isolated_home):
    spend_path = PATHS.home / "critic-daily-spend.json"
    spend_path.write_text("{not-json", encoding="utf-8")
    with pytest.raises(CriticSpendCorrupt):
        load_daily_critic_spend()


@pytest.mark.asyncio
async def test_corrupt_spend_ledger_evaluate_fails_closed(tmp_paths, isolated_home):
    spend_path = PATHS.home / "critic-daily-spend.json"
    spend_path.write_text("{not-json", encoding="utf-8")
    _write_rules(
        tmp_paths,
        "critic:\n  mode: always\n  max_daily_usd: 1.0\n  timeout_seconds: 60\n",
    )

    async def should_not_run(**_kwargs):
        raise AssertionError("must not call critic when ledger is corrupt")

    verdict = await evaluate_with_critic(
        make_task(),
        {"status": "completed", "summary": "ok"},
        complete_fn=should_not_run,
        model="gemini-3.1-flash-lite",
        engine="gemini",
        enforce_daily_cap=True,
        session_id="t",
        trace=False,
    )
    assert verdict.passed is False
    assert verdict.error_class == CRITIC_UNAVAILABLE
    assert verdict.skipped_reason == "daily_cap"


def test_spend_ledger_atomic_locked_update(tmp_paths, isolated_home):
    total = record_daily_critic_spend(0.01)
    assert total == pytest.approx(0.01)
    path = PATHS.home / "critic-daily-spend.json"
    assert path.exists()
    assert path.stat().st_mode & 0o777 == 0o600
    data = json.loads(path.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    reserved = reserve_daily_critic_spend(0.02, max_daily_usd=1.0)
    assert reserved == pytest.approx(0.03)
    # Concurrent-looking second reserve under the same flock path still serializes.
    reserved2 = reserve_daily_critic_spend(0.01, max_daily_usd=1.0)
    assert reserved2 == pytest.approx(0.04)


def test_reject_and_reopen_clear_critic_verdict(tmp_paths):
    task = make_task(
        task_id="task-clear-verdict",
        status="review",
        critic_verdict="passed",
        approval="auto",
    )
    write_task_file(
        PATHS.work / f"{task.frontmatter.id}.md", task.frontmatter, task.body
    )
    rejected = require(reject_task("task-clear-verdict", "nope"))
    assert rejected.frontmatter.status == "blocked"
    assert rejected.frontmatter.critic_verdict is None

    reopened, err = reopen_task("task-clear-verdict")
    assert err is None
    assert require(reopened).frontmatter.status == "queued"
    assert require(reopened).frontmatter.critic_verdict is None


def test_apply_critic_preserves_human_reject(tmp_paths):
    """A human Reject during an in-flight critic must never be overwritten with done."""
    task = make_task(
        task_id="task-reject-race",
        status="review",
        approval="auto",
        critic_verdict="grading",
        title="Fix typo in doc",
        body="quick",
    )
    write_task_file(
        PATHS.work / f"{task.frontmatter.id}.md", task.frontmatter, task.body
    )

    rejected = require(reject_task("task-reject-race", "human said no"))
    assert rejected.frontmatter.status == "blocked"

    pass_verdict = EvalVerdict(
        passed=True,
        scores={"overall": 1.0},
        feedback="looks good",
        layer="critic",
    )
    apply_critic_outcome(rejected, pass_verdict)
    refreshed = require(find_task_by_id("task-reject-race"))
    assert refreshed.frontmatter.status == "blocked"
    assert refreshed.frontmatter.critic_verdict is None
    assert "Rejected" in refreshed.body
    assert "human said no" in refreshed.body


@pytest.mark.asyncio
async def test_human_reject_during_in_flight_critic(tmp_paths):
    """Simulate Reject mid-call: claim, reject, then late apply must no-op."""
    task = make_task(
        task_id="task-inflight",
        status="review",
        approval="auto",
        critic_verdict="pending",
        title="Fix typo in readme",
        body="quick",
    )
    write_task_file(
        PATHS.work / f"{task.frontmatter.id}.md", task.frontmatter, task.body
    )

    claimed = require(claim_for_critic("task-inflight"))
    assert claimed.frontmatter.critic_verdict == "grading"

    gate = asyncio.Event()

    async def slow_pass(**_kwargs):
        from delegata.engines.tool_loop import AssistantTurn

        await gate.wait()
        return AssistantTurn(
            text='{"pass": true, "scores": {"overall": 1.0}, '
            '"failures": [], "feedback": "ok"}'
        )

    async def run_critic():
        return await evaluate_with_critic(
            claimed,
            {"status": "completed", "summary": "A useful summary with sources."},
            complete_fn=slow_pass,
            model="gemini-3.1-flash-lite",
            engine="gemini",
            session_id="inflight",
            trace=False,
        )

    critic_task = asyncio.create_task(run_critic())
    await asyncio.sleep(0.01)
    reject_task("task-inflight", "stop")
    gate.set()
    verdict = await critic_task
    assert verdict.passed is True
    apply_critic_outcome(claimed, verdict)
    refreshed = require(find_task_by_id("task-inflight"))
    assert refreshed.frontmatter.status == "blocked"
    assert refreshed.frontmatter.critic_verdict is None


@pytest.mark.asyncio
async def test_daemon_empty_summary_caught_by_layer_a(tmp_paths, sample_agent):
    _write_rules(
        tmp_paths,
        "critic:\n  mode: unreviewed\n  max_daily_usd: 1.0\n  timeout_seconds: 60\n",
    )
    task = make_task(
        task_id="task-empty-sum",
        status="review",
        approval="auto",
        title="Fix typo in doc",
        body="quick",
        critic_verdict="pending",
        acceptance=["Has summary"],
    )
    write_task_file(
        PATHS.work / f"{task.frontmatter.id}.md", task.frontmatter, task.body
    )

    async def should_not_run(**_kwargs):
        raise AssertionError("Layer B must not run after Layer A empty-summary fail")

    with patch(
        "delegata.daemon.make_critic_complete_fn",
        return_value=should_not_run,
    ):
        applied = await apply_pending_critics(["task-empty-sum"])
    assert applied == 1
    refreshed = require(find_task_by_id("task-empty-sum"))
    assert refreshed.frontmatter.status == "review"
    # Layer A failure is persisted (not left as grading / not promoted).
    assert refreshed.frontmatter.critic_verdict in ("failed", "unavailable")
    assert auto_done_sweep() == 0


@pytest.mark.asyncio
async def test_daemon_per_task_exception_isolation(tmp_paths, sample_agent):
    _write_rules(
        tmp_paths,
        "critic:\n  mode: unreviewed\n  max_daily_usd: 1.0\n  timeout_seconds: 60\n",
    )
    for task_id in ("task-iso-a", "task-iso-b"):
        task = make_task(
            task_id=task_id,
            status="review",
            approval="auto",
            title="Fix typo in doc",
            body="quick",
            critic_verdict="pending",
            acceptance=["Has summary"],
        )
        write_task_file(
            PATHS.work / f"{task.frontmatter.id}.md", task.frontmatter, task.body
        )

    async def boom(**_kwargs):
        raise OSError("ledger unavailable")

    with (
        patch("delegata.daemon.make_critic_complete_fn", return_value=boom),
        patch(
            "delegata.daemon.evaluate_run",
            side_effect=OSError("corrupt frontmatter"),
        ),
    ):
        applied = await apply_pending_critics(["task-iso-a", "task-iso-b"])
    assert applied == 2
    for task_id in ("task-iso-a", "task-iso-b"):
        refreshed = require(find_task_by_id(task_id))
        assert refreshed.frontmatter.status == "review"
        assert refreshed.frontmatter.critic_verdict == "unavailable"


@pytest.mark.asyncio
async def test_run_defers_integrations_while_critic_pending(tmp_paths, sample_agent):
    from unittest.mock import AsyncMock, MagicMock

    from delegata import run as run_mod

    _write_rules(
        tmp_paths,
        "critic:\n  mode: unreviewed\n  max_daily_usd: 1.0\n  timeout_seconds: 60\n",
    )
    (tmp_paths / "policies" / "integrations.yaml").write_text(
        "slack-draft:\n  enabled: true\n", encoding="utf-8"
    )
    task = make_task(
        task_id="task-defer-int",
        integrations=["slack-draft"],
        approval="auto",
        title="Fix typo in doc",
        body="quick",
    )
    write_task_file(
        PATHS.work / f"{task.frontmatter.id}.md", task.frontmatter, task.body
    )

    engine = MagicMock()
    engine.run = AsyncMock(
        return_value={
            "status": "completed",
            "summary": "done",
            "error": None,
            "runId": "r",
            "tokens_input": 1,
            "tokens_output": 1,
            "tokens_total": 2,
            "cost_usd": 0.0,
            "model": "m",
        }
    )
    called: list[str] = []

    def track_dispatch(task_file, summary):
        called.append(summary)
        return []

    with (
        patch.object(run_mod, "get_engine", return_value=engine),
        patch(
            "delegata.integrations.dispatch_integrations", side_effect=track_dispatch
        ),
    ):
        result = await run_mod.run_task("task-defer-int")
    assert result.status == "completed"
    assert called == []
    refreshed = require(find_task_by_id("task-defer-int"))
    assert refreshed.frontmatter.status == "review"
    assert refreshed.frontmatter.critic_verdict == "pending"


@pytest.mark.asyncio
async def test_claim_prevents_double_grade(tmp_paths):
    task = make_task(
        task_id="task-double",
        status="review",
        approval="auto",
        critic_verdict="pending",
        title="Fix typo",
        body="quick",
    )
    write_task_file(
        PATHS.work / f"{task.frontmatter.id}.md", task.frontmatter, task.body
    )
    first = claim_for_critic("task-double")
    second = claim_for_critic("task-double")
    assert first is not None
    assert first.frontmatter.critic_verdict == "grading"
    assert second is None


@pytest.mark.asyncio
async def test_evaluate_run_releases_grading_on_oserror(tmp_paths):
    """Ledger/OSError after claim must not leave the task stuck in grading."""
    task = make_task(
        task_id="task-oserror-grade",
        status="review",
        approval="auto",
        critic_verdict="pending",
        title="Fix typo in doc",
        body="quick",
        acceptance=["Has summary"],
    )
    path = PATHS.work / f"{task.frontmatter.id}.md"
    write_task_file(path, task.frontmatter, task.body)

    async def boom(*_args, **_kwargs):
        raise OSError("ledger unavailable")

    with (
        patch("delegata.eval.evaluate_with_critic", side_effect=boom),
        pytest.raises(OSError, match="ledger unavailable"),
    ):
        await evaluate_run(
            task,
            {"status": "completed", "summary": "A useful summary with sources."},
            complete_fn=None,
            session_id="oserror-grade",
            enforce_daily_cap=False,
        )

    refreshed = require(find_task_by_id("task-oserror-grade"))
    assert refreshed.frontmatter.status == "review"
    assert refreshed.frontmatter.critic_verdict == "unavailable"


@pytest.mark.asyncio
async def test_evaluate_run_releases_grading_on_cancel(tmp_paths):
    """Cancellation after claim must reset grading → unavailable."""
    task = make_task(
        task_id="task-cancel-grade",
        status="review",
        approval="auto",
        critic_verdict="pending",
        title="Fix typo in doc",
        body="quick",
        acceptance=["Has summary"],
    )
    write_task_file(
        PATHS.work / f"{task.frontmatter.id}.md", task.frontmatter, task.body
    )

    started = asyncio.Event()
    release = asyncio.Event()

    async def slow(*_args, **_kwargs):
        started.set()
        await release.wait()
        raise AssertionError("should have been cancelled")

    with patch("delegata.eval.evaluate_with_critic", side_effect=slow):
        graded = asyncio.create_task(
            evaluate_run(
                task,
                {"status": "completed", "summary": "A useful summary with sources."},
                complete_fn=None,
                session_id="cancel-grade",
                enforce_daily_cap=False,
            )
        )
        await asyncio.wait_for(started.wait(), timeout=1.0)
        mid = require(find_task_by_id("task-cancel-grade"))
        assert mid.frontmatter.critic_verdict == "grading"
        graded.cancel()
        with pytest.raises(asyncio.CancelledError):
            await graded

    refreshed = require(find_task_by_id("task-cancel-grade"))
    assert refreshed.frontmatter.status == "review"
    assert refreshed.frontmatter.critic_verdict == "unavailable"
    release.set()


@pytest.mark.asyncio
async def test_daemon_reclaims_stale_grading(tmp_paths, sample_agent):
    import os

    from delegata.run import write_run_log

    _write_rules(
        tmp_paths,
        "critic:\n  mode: unreviewed\n  max_daily_usd: 1.0\n  timeout_seconds: 30\n",
    )
    task = make_task(
        task_id="task-stale-grade",
        status="review",
        approval="auto",
        title="Fix typo in doc",
        body="quick",
        critic_verdict="grading",
        acceptance=["Has summary"],
    )
    path = PATHS.work / f"{task.frontmatter.id}.md"
    write_task_file(path, task.frontmatter, task.body)
    write_run_log(
        task,
        {
            "status": "completed",
            "summary": "A useful summary with sources.",
            "error": None,
            "runId": "stale-grade-run",
            "agentId": "daemon",
            "engine": "gemini",
            "files_changed": [],
            "tokens_input": 1,
            "tokens_output": 1,
            "tokens_total": 2,
            "cost_usd": 0.0,
            "model": "m",
        },
    )
    # Older than max(2 * 30, 120) = 120s so a hard kill is recoverable.
    stale_mtime = time.time() - grading_stale_after_seconds(30) - 5
    os.utime(path, (stale_mtime, stale_mtime))

    # Fresh grading must not be reclaimed yet.
    fresh = make_task(
        task_id="task-fresh-grade",
        status="review",
        approval="auto",
        title="Fix typo in readme",
        body="quick",
        critic_verdict="grading",
        acceptance=["Has summary"],
    )
    write_task_file(
        PATHS.work / f"{fresh.frontmatter.id}.md", fresh.frontmatter, fresh.body
    )

    applied = await apply_pending_critics(["task-stale-grade", "task-fresh-grade"])
    assert applied == 1
    stale = require(find_task_by_id("task-stale-grade"))
    assert stale.frontmatter.status == "review"
    assert stale.frontmatter.critic_verdict == "unavailable"
    still_fresh = require(find_task_by_id("task-fresh-grade"))
    assert still_fresh.frontmatter.critic_verdict == "grading"
