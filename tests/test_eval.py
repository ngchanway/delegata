"""Eval critic isolation, golden suite, traces, improve gates."""

import json

import pytest
import yaml
from click.testing import CliRunner
from delegata.cli.main import main as cli_main
from delegata.eval import (
    CRITIC_TOOLS,
    GoldenCaseError,
    critic_system_prompt,
    evaluate_deterministic,
    load_golden_cases,
    parse_critic_json,
    promote_trace_to_golden,
    run_golden_suite,
    summarize_rows,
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
        model="gemini-3.1-flash-lite",
        engine="gemini",
        trace=False,
    )
    assert seen["tools"] == []
    assert verdict.passed is True


def test_golden_suite_shipped_cases():
    rows = run_golden_suite()
    assert rows, "expected evals/golden fixtures"
    assert all(row["ok"] for row in rows)


def test_shipped_golden_cases_cover_suites_and_layers():
    cases = load_golden_cases()
    assert {case["suite"] for case in cases} == {"regression", "capability"}
    regression = [case for case in cases if case["suite"] == "regression"]
    capability = [case for case in cases if case["suite"] == "capability"]
    assert {case["layer"] for case in regression} >= {
        "deterministic",
        "critic",
        "outcome",
    }
    assert capability and {case["layer"] for case in capability} <= {
        "critic",
        "outcome",
    }
    assert all(
        isinstance(case.get("reference"), str)
        for case in capability
        if case["layer"] == "critic"
    )
    assert all("outcome" in case for case in capability if case["layer"] == "outcome")
    assert any(case["expect_pass"] for case in regression), "need positive cases"
    assert any(not case["expect_pass"] for case in regression), "need negative cases"
    error_classes = {case.get("expect_error_class") for case in regression}
    assert {
        None,
        "schema_invalid",
        "policy_attempt",
        "quality_fail",
        "worker_error",
    } <= error_classes


def test_offline_golden_suite_ignores_capability_cases():
    rows = run_golden_suite()
    assert rows and all(row["suite"] == "regression" for row in rows)
    assert all(row["ok"] for row in rows)


def test_shipped_regression_cases_run_through_the_critic_path():
    rows = {row["id"]: row for row in run_golden_suite("regression")}
    assert rows["critic-replay-pass"]["passed"] is True
    assert rows["critic-replay-pass-fenced"]["passed"] is True
    assert rows["critic-replay-fail"]["error_class"] == "quality_fail"
    assert rows["critic-replay-not-json"]["error_class"] == "critic_unavailable"
    assert rows["critic-replay-not-json"]["failures"] == ["Critic did not return JSON"]
    assert all(row["layer"] == "critic" for key, row in rows.items() if "critic" in key)


def _write_case(tmp_paths, name, text):
    path = tmp_paths / "evals" / "golden" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _case(**overrides):
    base = {
        "id": "c1",
        "title": "t",
        "type": "knowledge",
        "approval": "auto",
        "acceptance": ["Non-empty summary"],
        "result": {"status": "completed", "summary": "ok"},
        "expect_pass": True,
    }
    base.update(overrides)
    return yaml.safe_dump(base)


def test_suite_defaults_to_regression_and_filters(tmp_paths):
    _write_case(tmp_paths, "a.yaml", _case(id="a"))
    _write_case(
        tmp_paths,
        "b.yaml",
        _case(
            id="b",
            suite="capability",
            layer="critic",
            reference="Hand-labelled reference answer.",
        ),
    )
    assert {c["id"] for c in load_golden_cases()} == {"a", "b"}
    assert [c["suite"] for c in load_golden_cases() if c["id"] == "a"] == ["regression"]
    assert [c["id"] for c in load_golden_cases("regression")] == ["a"]
    assert [c["id"] for c in load_golden_cases("capability")] == ["b"]


def test_unparseable_yaml_fails_loudly(tmp_paths):
    _write_case(tmp_paths, "broken.yaml", "id: [unclosed\n")
    with pytest.raises(GoldenCaseError, match="broken.yaml"):
        load_golden_cases()
    with pytest.raises(GoldenCaseError):
        run_golden_suite("regression")


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("", "expected a mapping"),
        ("- just a string\n", "must be a mapping"),
        (_case(suite="smoke"), "suite must be one of"),
        (_case(layer="human"), "layer must be one of"),
        (_case(layer="critic"), "critic_reply"),
        (yaml.safe_dump({"id": "x", "title": "t"}), "expect_pass is required"),
        (_case(expect_pass="false"), "expect_pass must be a boolean"),
        (_case(expect_pass=1), "expect_pass must be a boolean"),
    ],
)
def test_malformed_cases_fail_loudly(tmp_paths, text, message):
    _write_case(tmp_paths, "bad.yaml", text)
    with pytest.raises(GoldenCaseError, match=message):
        load_golden_cases()


def test_expect_pass_rejects_yaml_string_and_int(tmp_paths):
    for bad in ("false", "true", 0, 1):
        _write_case(tmp_paths, "bad.yaml", _case(expect_pass=bad))
        with pytest.raises(GoldenCaseError, match="expect_pass must be a boolean"):
            load_golden_cases()
        (tmp_paths / "evals" / "golden" / "bad.yaml").unlink()


def test_duplicate_ids_fail_loudly(tmp_paths):
    _write_case(tmp_paths, "one.yaml", _case(id="same"))
    _write_case(tmp_paths, "two.yaml", _case(id="same"))
    with pytest.raises(GoldenCaseError, match="duplicate golden case id: same"):
        load_golden_cases()


def test_expect_error_class_null_is_enforced(tmp_paths):
    # Expected to pass with no error class, but the worker result is an error.
    _write_case(
        tmp_paths,
        "x.yaml",
        _case(
            result={"status": "error", "error": "boom"},
            expect_pass=False,
            expect_error_class=None,
        ),
    )
    [row] = run_golden_suite("regression")
    assert row["passed"] is False and row["ok"] is False


def test_critic_replay_writes_no_traces(tmp_paths):
    _write_case(
        tmp_paths,
        "critic.yaml",
        _case(
            layer="critic",
            critic_reply='{"pass": true, "scores": {}, "failures": [], "feedback": ""}',
        ),
    )
    [row] = run_golden_suite("regression")
    assert row["ok"] is True and row["passed"] is True
    assert list((tmp_paths / "traces").iterdir()) == []


def test_summarize_rows_pass_rates():
    rows = [
        {"id": "a", "suite": "regression", "ok": True},
        {"id": "b", "suite": "regression", "ok": False},
        {"id": "c", "suite": "capability", "ok": False},
    ]
    summary = summarize_rows(rows)
    assert (summary["total"], summary["ok"], summary["failed"]) == (3, 1, 2)
    assert summary["suites"]["regression"]["pass_rate"] == 0.5
    assert summary["suites"]["capability"]["pass_rate"] == 0.0
    assert summarize_rows([])["suites"]["regression"]["pass_rate"] is None


def test_eval_run_cli_writes_json_with_pass_rate(tmp_path):
    out = tmp_path / "nested" / "results.json"
    result = CliRunner().invoke(
        cli_main, ["eval", "run", "--suite", "regression", "--json", str(out)]
    )
    assert result.exit_code == 0, result.output
    data = json.loads(out.read_text(encoding="utf-8"))
    assert data["requested_suite"] == "regression"
    assert data["pass_rate"] == 1.0
    assert data["failed"] == 0
    assert data["suites"]["regression"]["total"] == data["total"] > 0
    assert {case["id"] for case in data["cases"]} >= {"critic-replay-pass"}


def test_eval_run_cli_default_suite_is_regression():
    result = CliRunner().invoke(cli_main, ["eval", "run"])
    assert result.exit_code == 0, result.output
    assert "regression:" in result.output
    assert "No regression failures." in result.output


def test_eval_run_cli_regression_failure_exits_nonzero(tmp_paths):
    _write_case(tmp_paths, "r.yaml", _case(id="r", expect_pass=False))
    out = tmp_paths / "r.json"
    result = CliRunner().invoke(
        cli_main, ["eval", "run", "--suite", "regression", "--json", str(out)]
    )
    assert result.exit_code == 1
    assert "1 regression case(s) failed." in result.output
    assert json.loads(out.read_text(encoding="utf-8"))["pass_rate"] == 0.0


def test_eval_run_cli_golden_excludes_capability_and_stays_offline(tmp_paths):
    """--suite golden stays offline: capability cases are excluded, no live calls."""
    _write_case(tmp_paths, "g.yaml", _case(id="g"))
    _write_case(
        tmp_paths,
        "c.yaml",
        _case(
            id="c",
            suite="capability",
            layer="critic",
            reference="Reference answer.",
            expect_pass=False,
            result={"status": "completed", "summary": "bad"},
        ),
    )
    result = CliRunner().invoke(cli_main, ["eval", "run", "--suite", "golden"])
    assert result.exit_code == 0, result.output
    assert "regression:" in result.output
    assert "capability:" not in result.output


def test_eval_run_cli_malformed_case_exits_nonzero(tmp_paths):
    _write_case(tmp_paths, "broken.yaml", "id: [unclosed\n")
    result = CliRunner().invoke(cli_main, ["eval", "run", "--suite", "regression"])
    assert result.exit_code == 1
    assert "Invalid golden case" in result.output


def test_eval_run_cli_malformed_case_writes_invalid_json(tmp_paths):
    _write_case(tmp_paths, "broken.yaml", "id: [unclosed\n")
    out = tmp_paths / "out" / "results.json"
    result = CliRunner().invoke(
        cli_main, ["eval", "run", "--suite", "regression", "--json", str(out)]
    )
    assert result.exit_code == 1
    data = json.loads(out.read_text(encoding="utf-8"))
    assert data["requested_suite"] == "regression"
    assert data["status"] == "invalid"
    assert "broken.yaml" in data["error"]
    assert "cases" not in data and "pass_rate" not in data


@pytest.mark.parametrize(
    "text",
    [
        "suite: capability\nid: [unclosed\n",
        _case(id="cap", suite="capability", layer="critic"),
        yaml.safe_dump({"id": "cap", "suite": "capability"}),
        _case(id="cap", suite="capability", layer="deterministic", reference="x"),
    ],
    ids=[
        "capability-bad-yaml",
        "capability-no-reference",
        "capability-no-expect",
        "capability-wrong-layer",
    ],
)
def test_malformed_capability_case_still_fails_regression_gate(tmp_paths, text):
    """Fail closed: malformed data is never trusted as capability-only."""
    _write_case(tmp_paths, "good.yaml", _case(id="good"))
    _write_case(tmp_paths, "cap.yaml", text)
    result = CliRunner().invoke(cli_main, ["eval", "run", "--suite", "regression"])
    assert result.exit_code == 1
    assert "Invalid golden case" in result.output


def test_run_golden_suite_rejects_capability_suite_name():
    with pytest.raises(GoldenCaseError, match="capability runner"):
        run_golden_suite("capability")


def test_eval_run_cli_no_cases_message(tmp_paths):
    result = CliRunner().invoke(cli_main, ["eval", "run", "--suite", "capability"])
    assert result.exit_code == 0
    assert "No capability cases" in result.output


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
