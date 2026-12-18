"""Live capability suite: multi-trial aggregation, cost cap, JSON, regression isolation."""

from __future__ import annotations

import json
from typing import Any

import pytest
import yaml
from click.testing import CliRunner
from delegata.cli.main import main as cli_main
from delegata.engines.tool_loop import AssistantTurn
from delegata.eval import (
    DEFAULT_CAPABILITY_MODEL,
    DEFAULT_CAPABILITY_TRIALS,
    DEFAULT_MAX_COST_USD,
    BudgetExceeded,
    CostTracker,
    GoldenCaseError,
    aggregate_trial_metrics,
    evaluate_with_critic,
    load_golden_cases,
    run_capability_suite,
    run_golden_suite,
    summarize_capability_rows,
    trial_pass_all_k,
    trial_pass_at_k,
)
from tests.conftest import make_task


def _write_case(tmp_paths, name: str, text: str):
    path = tmp_paths / "evals" / "golden" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _capability_case(**overrides: Any) -> str:
    base: dict[str, Any] = {
        "id": "cap-1",
        "suite": "capability",
        "layer": "critic",
        "title": "t",
        "type": "knowledge",
        "approval": "auto",
        "acceptance": ["Executive summary present"],
        "reference": "Executive summary: Prefer option B. Uncertainty: pricing unverified.",
        "result": {
            "status": "completed",
            "summary": "Executive summary: Prefer option B. Uncertainty: pricing unverified.",
        },
        "expect_pass": True,
    }
    base.update(overrides)
    return yaml.safe_dump(base)


def _pass_turn(tokens_in: int = 100, tokens_out: int = 50) -> AssistantTurn:
    return AssistantTurn(
        text='{"pass": true, "scores": {"overall": 1.0}, "failures": [], "feedback": "ok"}',
        tokens_input=tokens_in,
        tokens_output=tokens_out,
    )


def _fail_turn(tokens_in: int = 100, tokens_out: int = 50) -> AssistantTurn:
    return AssistantTurn(
        text='{"pass": false, "scores": {"overall": 0.1}, "failures": ["weak"], "feedback": "fix"}',
        tokens_input=tokens_in,
        tokens_output=tokens_out,
    )


def test_trial_aggregation_helpers():
    assert trial_pass_at_k([False, True, False]) is True
    assert trial_pass_at_k([False, False]) is False
    assert trial_pass_all_k([True, True, True], 3) is True
    assert trial_pass_all_k([True, False, True], 3) is False
    assert trial_pass_all_k([], 3) is False
    # Fewer than k completed trials is never pass^k, even if all completed passed.
    assert trial_pass_all_k([True], 3) is False
    assert trial_pass_all_k([True, True], 3) is False
    metrics = aggregate_trial_metrics([True, False, True], trials=3)
    assert metrics["trials_completed"] == 3
    assert metrics["trials_ok"] == 2
    assert metrics["pass_rate"] == pytest.approx(0.6667)
    assert metrics["pass_at_k"] is True
    assert metrics["pass_all_k"] is False
    partial = aggregate_trial_metrics([True], trials=3)
    assert partial["pass_at_k"] is True
    assert partial["pass_all_k"] is False


def test_cost_tracker_refuses_new_calls_at_cap():
    tracker = CostTracker(max_cost_usd=0.01)
    # gemini-3.1-flash-lite: $0.25 / $1.50 per 1M → 20k in + 4k out = 0.005 + 0.006 = 0.011
    cost = tracker.record(DEFAULT_CAPABILITY_MODEL, 20_000, 4_000)
    assert cost > 0
    assert tracker.budget_hit is True
    with pytest.raises(BudgetExceeded):
        tracker.ensure_can_start()


def test_cost_tracker_rejects_non_finite_and_negative_caps():
    for bad in (float("nan"), float("inf"), float("-inf"), -0.01, True, False):
        with pytest.raises(ValueError, match="max_cost_usd"):
            CostTracker(max_cost_usd=bad)  # type: ignore[arg-type]


def test_run_capability_suite_rejects_non_finite_max_cost():
    async def unused(**_kwargs):
        raise AssertionError("should not run")

    for bad in (float("nan"), float("inf"), float("-inf"), -1.0):
        with pytest.raises(GoldenCaseError, match="max_cost_usd"):
            run_capability_suite(trials=1, max_cost_usd=bad, complete_fn=unused)


def test_cost_tracker_allows_calls_under_cap():
    tracker = CostTracker(max_cost_usd=1.0)
    tracker.record(DEFAULT_CAPABILITY_MODEL, 100, 50)
    tracker.ensure_can_start()
    assert tracker.budget_hit is False
    snap = tracker.snapshot()
    assert snap["tokens_input"] == 100
    assert snap["tokens_output"] == 50
    assert snap["cost_usd"] > 0


@pytest.mark.asyncio
async def test_evaluate_with_critic_records_cost_and_uses_pinned_model(tmp_paths):
    seen: dict[str, Any] = {}

    async def complete_fn(**kwargs):
        seen["model"] = kwargs["model"]
        seen["system"] = kwargs["system"]
        return _pass_turn(200, 80)

    tracker = CostTracker(max_cost_usd=1.0)
    task = make_task()
    verdict = await evaluate_with_critic(
        task,
        {"status": "completed", "summary": "Executive summary: ok."},
        complete_fn=complete_fn,
        session_id="cap",
        trace=False,
        model=DEFAULT_CAPABILITY_MODEL,
        reference="Executive summary: ok.",
        cost_tracker=tracker,
    )
    assert seen["model"] == DEFAULT_CAPABILITY_MODEL
    assert "Hand-labelled reference answer" in seen["system"]
    assert verdict.passed is True
    assert verdict.tokens_input == 200
    assert verdict.cost_usd == tracker.spent_usd
    assert verdict.cost_usd > 0


def test_multi_trial_pass_at_k_and_pass_all_k(tmp_paths):
    _write_case(tmp_paths, "c.yaml", _capability_case(id="mixed"))
    replies = [_pass_turn(), _fail_turn(), _pass_turn()]

    async def complete_fn(**_kwargs):
        return replies.pop(0)

    summary = run_capability_suite(
        trials=3,
        max_cost_usd=1.0,
        complete_fn=complete_fn,
        model=DEFAULT_CAPABILITY_MODEL,
    )
    assert summary["status"] == "completed"
    assert summary["budget_hit"] is False
    [row] = summary["cases"]
    assert [t["ok"] for t in row["trials"]] == [True, False, True]
    assert row["pass_rate"] == pytest.approx(0.6667)
    assert row["pass_at_k"] is True
    assert row["pass_all_k"] is False
    assert row["pass^k"] is False
    assert row["ok"] is True  # case ok follows pass@k
    assert summary["pass_at_k"] == 1.0
    assert summary["pass_all_k"] == 0.0
    assert summary["pass^k"] == 0.0
    assert summary["cost_usd"] > 0
    assert summary["tokens_input"] == 300
    assert summary["tokens_output"] == 150


def test_hard_cost_cap_stops_before_next_call(tmp_paths):
    _write_case(tmp_paths, "a.yaml", _capability_case(id="a"))
    _write_case(tmp_paths, "b.yaml", _capability_case(id="b"))
    calls: list[int] = []

    async def complete_fn(**_kwargs):
        calls.append(1)
        # Expensive enough that one call exceeds a tiny cap after recording.
        return _pass_turn(tokens_in=100_000, tokens_out=50_000)

    summary = run_capability_suite(
        trials=3,
        max_cost_usd=0.01,
        complete_fn=complete_fn,
        model=DEFAULT_CAPABILITY_MODEL,
    )
    assert summary["status"] == "budget_stopped"
    assert summary["budget_hit"] is True
    assert summary["cost_usd"] >= 0.01
    # First trial of first case may complete; further calls must stop.
    assert len(calls) == 1
    first = summary["cases"][0]
    assert first["trials_completed"] == 1
    assert first["pass_at_k"] is True
    assert first["pass_all_k"] is False
    assert first["pass^k"] is False
    assert summary["cases"][1]["skipped"] is True
    assert summary["cases"][1]["skip_reason"] == "budget_hit"


def test_budget_stopped_partial_all_pass_is_not_pass_all_k(tmp_paths):
    """pass^k requires full k trials; one passing trial under a tiny cap is not enough."""
    _write_case(tmp_paths, "a.yaml", _capability_case(id="partial-pass"))

    async def complete_fn(**_kwargs):
        return _pass_turn(tokens_in=100_000, tokens_out=50_000)

    summary = run_capability_suite(
        trials=3,
        max_cost_usd=0.01,
        complete_fn=complete_fn,
        model=DEFAULT_CAPABILITY_MODEL,
    )
    [row] = summary["cases"]
    assert row["trials_completed"] == 1
    assert row["trials"][0]["ok"] is True
    assert row["pass_at_k"] is True
    assert row["pass_all_k"] is False
    assert row["pass^k"] is False
    assert summary["pass_all_k"] == 0.0
    assert summary["pass^k"] == 0.0


def test_capability_json_includes_partial_budget_fields(tmp_paths):
    _write_case(tmp_paths, "a.yaml", _capability_case(id="a"))

    async def complete_fn(**_kwargs):
        return _pass_turn(80_000, 40_000)

    summary = run_capability_suite(
        trials=3,
        max_cost_usd=0.01,
        complete_fn=complete_fn,
        model=DEFAULT_CAPABILITY_MODEL,
    )
    assert summary["status"] == "budget_stopped"
    assert "cost_usd" in summary and "tokens_input" in summary
    assert summary["budget_hit"] is True
    assert summary["max_cost_usd"] == 0.01
    assert summary["model"] == DEFAULT_CAPABILITY_MODEL
    assert summary["trials"] == 3
    assert summary["cases"][0]["trials_completed"] == 1


def test_capability_cli_with_mocked_engine(tmp_paths, monkeypatch, tmp_path):
    _write_case(tmp_paths, "c.yaml", _capability_case(id="cli-cap", expect_pass=True))
    turns = [_pass_turn(), _pass_turn(), _pass_turn()]

    class FakeEngine:
        async def complete(self, **_kwargs):
            return turns.pop(0)

    monkeypatch.setattr("delegata.engines.index.get_engine", lambda _name: FakeEngine())
    out = tmp_path / "out.json"
    result = CliRunner().invoke(
        cli_main,
        [
            "eval",
            "run",
            "--suite",
            "capability",
            "--trials",
            "3",
            "--max-cost-usd",
            "1.0",
            "--engine",
            "gemini",
            "--model",
            DEFAULT_CAPABILITY_MODEL,
            "--json",
            str(out),
        ],
    )
    assert result.exit_code == 0, result.output
    assert "does not gate" in result.output
    data = json.loads(out.read_text(encoding="utf-8"))
    assert data["requested_suite"] == "capability"
    assert data["status"] == "completed"
    assert data["pass_rate"] == 1.0
    assert data["pass_at_k"] == 1.0
    assert data["pass_all_k"] == 1.0
    assert data["pass^k"] == 1.0
    assert data["budget_hit"] is False
    assert data["cases"][0]["trials_completed"] == 3


def test_capability_cli_error_writes_json(tmp_paths, monkeypatch, tmp_path):
    _write_case(tmp_paths, "c.yaml", _capability_case(id="err-cap"))

    class BoomEngine:
        async def complete(self, **_kwargs):
            raise RuntimeError("no credentials")

    # Fail before any case: patch run to raise at engine resolve time by making
    # the first complete explode — suite records per-trial errors and still exits 0.
    monkeypatch.setattr("delegata.engines.index.get_engine", lambda _name: BoomEngine())
    out = tmp_path / "err.json"
    result = CliRunner().invoke(
        cli_main,
        [
            "eval",
            "run",
            "--suite",
            "capability",
            "--trials",
            "1",
            "--max-cost-usd",
            "1.0",
            "--json",
            str(out),
        ],
    )
    assert result.exit_code == 0, result.output
    data = json.loads(out.read_text(encoding="utf-8"))
    assert data["status"] == "completed"
    trial = data["cases"][0]["trials"][0]
    assert trial["ok"] is False
    # evaluate_with_critic fail-closes provider errors as critic_unavailable
    # rather than raising into the suite harness.
    detail = trial.get("error") or trial.get("feedback") or ""
    assert "no credentials" in detail
    assert trial.get("error_class") in ("worker_error", "critic_unavailable", None) or (
        "no credentials" in detail
    )


def test_capability_cli_invalid_flags_on_regression():
    result = CliRunner().invoke(
        cli_main, ["eval", "run", "--suite", "regression", "--trials", "3"]
    )
    assert result.exit_code == 2
    assert "only to --suite capability" in result.output


@pytest.mark.parametrize("bad", ["nan", "inf", "-inf", "-0.5"])
def test_capability_cli_rejects_non_finite_max_cost(tmp_paths, bad):
    _write_case(tmp_paths, "c.yaml", _capability_case(id="cap-bad-cost"))
    result = CliRunner().invoke(
        cli_main,
        [
            "eval",
            "run",
            "--suite",
            "capability",
            "--max-cost-usd",
            bad,
            "--trials",
            "1",
        ],
    )
    assert result.exit_code == 1
    assert "max_cost_usd" in result.output or "Invalid golden case" in result.output


def test_capability_cli_malformed_writes_invalid_json(tmp_paths, tmp_path):
    _write_case(tmp_paths, "bad.yaml", "suite: capability\nid: [unclosed\n")
    out = tmp_path / "bad.json"
    result = CliRunner().invoke(
        cli_main, ["eval", "run", "--suite", "capability", "--json", str(out)]
    )
    assert result.exit_code == 1
    data = json.loads(out.read_text(encoding="utf-8"))
    assert data["status"] == "invalid"
    assert data["requested_suite"] == "capability"


def test_regression_suite_stays_offline_with_capability_cases_present(
    tmp_paths, monkeypatch
):
    calls: list[int] = []

    async def boom(**_kwargs):
        calls.append(1)
        raise AssertionError("regression must not call the live critic")

    class BoomEngine:
        complete = staticmethod(boom)

    monkeypatch.setattr("delegata.engines.index.get_engine", lambda _name: BoomEngine())
    _write_case(
        tmp_paths,
        "r.yaml",
        yaml.safe_dump(
            {
                "id": "r1",
                "suite": "regression",
                "title": "t",
                "type": "knowledge",
                "approval": "auto",
                "acceptance": ["Non-empty summary"],
                "result": {"status": "completed", "summary": "ok"},
                "expect_pass": True,
            }
        ),
    )
    _write_case(tmp_paths, "c.yaml", _capability_case(id="c1"))

    rows = run_golden_suite("regression")
    assert len(rows) == 1
    assert rows[0]["id"] == "r1"
    assert rows[0]["ok"] is True
    assert calls == []

    result = CliRunner().invoke(cli_main, ["eval", "run", "--suite", "regression"])
    assert result.exit_code == 0, result.output
    assert calls == []


def test_shipped_capability_cases_load_and_regression_unaffected():
    capability = load_golden_cases("capability")
    assert {case["id"] for case in capability} >= {
        "capability-knowledge-good",
        "capability-knowledge-weak",
        "capability-code-files",
        "capability-outcome-file-pass",
        "capability-approval-gate",
    }
    assert 12 <= len(capability) <= 15
    assert {case["layer"] for case in capability} == {"critic", "outcome"}
    regression_rows = run_golden_suite("regression")
    assert all(row["suite"] == "regression" for row in regression_rows)
    assert all(row["ok"] for row in regression_rows)
    assert len(regression_rows) >= 16


def test_summarize_capability_rows_empty():
    summary = summarize_capability_rows(
        [],
        trials=DEFAULT_CAPABILITY_TRIALS,
        cost=CostTracker(max_cost_usd=DEFAULT_MAX_COST_USD),
        engine="gemini",
        model=DEFAULT_CAPABILITY_MODEL,
        status="empty",
    )
    assert summary["status"] == "empty"
    assert summary["pass_rate"] is None
    assert summary["pass^1"] is None
    assert summary["pass_at_k"] is None
    assert summary["total"] == 0
    assert summary["failed"] == 0
    assert summary["skipped"] == 0


def test_capability_defaults_match_acceptance():
    assert DEFAULT_CAPABILITY_TRIALS == 3
    assert DEFAULT_MAX_COST_USD == 0.50
    assert DEFAULT_CAPABILITY_MODEL == "gemini-3.1-flash-lite"


def test_capability_rejects_bad_trials():
    async def unused(**_kwargs):
        raise AssertionError("should not run")

    with pytest.raises(GoldenCaseError, match="trials"):
        run_capability_suite(trials=0, complete_fn=unused)
