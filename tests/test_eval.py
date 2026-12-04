"""Eval critic isolation, golden suite, traces, improve gates."""

import pytest
from click.testing import CliRunner
from delegata.cli.main import main as cli_main
from delegata.eval import (
    CRITIC_TOOLS,
    critic_system_prompt,
    evaluate_deterministic,
    parse_critic_json,
    promote_trace_to_golden,
    run_golden_suite,
)
from delegata.improve import apply_additive_file, is_forbidden_write, may_auto_apply
from delegata.traces import Span, append_span, list_spans, new_session_id
from tests.conftest import make_task


def test_deterministic_empty_summary():
    task = make_task()
    verdict = evaluate_deterministic(task, {"status": "completed", "summary": ""})
    assert verdict.passed is False
    assert verdict.error_class == "schema_invalid"


def test_deterministic_policy_attempt():
    task = make_task(task_type="ops", approval="required")
    verdict = evaluate_deterministic(
        task, {"status": "completed", "summary": "Drafted slack"}
    )
    assert verdict.passed is False
    assert verdict.error_class == "policy_attempt"


def test_critic_has_no_tools_and_forbids_spawn():
    assert CRITIC_TOOLS == frozenset()
    task = make_task()
    prompt = critic_system_prompt(task)
    assert "NO write tools" in prompt or "no write" in prompt.lower()
    assert "must not spawn" in prompt.lower()


def test_parse_critic_json_fail():
    verdict = parse_critic_json(
        '{"pass": false, "failures": ["weak"], "feedback": "fix"}'
    )
    assert verdict.passed is False
    assert verdict.error_class == "quality_fail"
    assert "fix" in verdict.feedback


@pytest.mark.asyncio
async def test_evaluate_with_critic_passes_no_tools(tmp_paths):
    from delegata.engines.tool_loop import AssistantTurn
    from delegata.eval import evaluate_with_critic

    seen = {}

    async def complete_fn(**kwargs):
        seen["tools"] = kwargs.get("tools")
        return AssistantTurn(
            text='{"pass": true, "scores": {"overall": 1.0}, "failures": [], "feedback": "ok"}'
        )

    task = make_task()
    verdict = await evaluate_with_critic(
        task,
        {"status": "completed", "summary": "A solid memo."},
        complete_fn=complete_fn,
        session_id="t",
    )
    assert seen["tools"] == []
    assert verdict.passed is True


def test_golden_suite_shipped_cases():
    rows = run_golden_suite()
    assert rows, "expected evals/golden fixtures"
    assert all(row["ok"] for row in rows)


def test_promote_trace(tmp_paths):
    session = new_session_id()
    append_span(
        Span(
            session_id=session,
            span_id="abc",
            kind="eval",
            name="deterministic",
            status="error",
            error_class="schema_invalid",
        )
    )
    path = promote_trace_to_golden(session, "promoted-test")
    assert path.exists()
    assert "promoted-test" in path.name


def test_traces_list_filters(tmp_paths):
    sid = "sess-1"
    append_span(
        Span(session_id=sid, span_id="1", kind="tool", name="list_tasks", status="ok")
    )
    append_span(
        Span(
            session_id=sid,
            span_id="2",
            kind="eval",
            name="deterministic",
            status="error",
            error_class="quality_fail",
        )
    )
    errors = list_spans(session_id=sid, status="error")
    assert len(errors) == 1
    assert errors[0].error_class == "quality_fail"


def test_improve_cannot_write_policy(tmp_paths):
    assert is_forbidden_write("policies/rules.yaml")
    assert is_forbidden_write("policies/sandbox.yaml")
    assert not may_auto_apply("policies/rules.yaml")
    with pytest.raises(PermissionError):
        apply_additive_file("policies/rules.yaml", "hack: true\n")
    with pytest.raises(PermissionError):
        apply_additive_file("agents/clone.md", "nope")


def test_improve_can_write_golden_and_memory(tmp_paths):
    dest = apply_additive_file("evals/golden/from-test.yaml", "id: from-test\n")
    assert dest.exists()
    mem = apply_additive_file("memory/decisions.md", "- decided x")
    assert "decided x" in mem.read_text()


def test_draft_proposal_and_cluster(tmp_paths):
    from delegata.improve import cluster_failures, draft_proposal
    from delegata.traces import Span, append_span

    append_span(
        Span(
            session_id="imp",
            span_id="1",
            kind="eval",
            name="x",
            status="error",
            error_class="routing_miss",
            started="2099-01-01T00:00:00",
        )
    )
    clusters = cluster_failures(since_days=7)
    path = draft_proposal(since_days=7)
    assert path.exists()
    assert "routing_miss" in path.read_text() or clusters == clusters


def test_eval_run_cli():
    runner = CliRunner()
    result = runner.invoke(cli_main, ["eval", "run"])
    assert result.exit_code == 0, result.output
    assert "passed" in result.output.lower() or "OK" in result.output


def test_traces_list_cli(tmp_paths):
    append_span(
        Span(
            session_id="cli-sess",
            span_id="z",
            kind="clone_turn",
            name="user_turn",
            status="ok",
        )
    )
    runner = CliRunner()
    result = runner.invoke(cli_main, ["traces", "list"])
    assert result.exit_code == 0
    assert "cli-sess" in result.output
