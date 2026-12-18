"""Week-over-week pass^k summary helpers for the weekly capability workflow."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

from delegata.eval import (
    CostTracker,
    aggregate_trial_metrics,
    compute_pass_k_wow_delta,
    extract_pass_k_metrics,
    format_capability_step_summary,
    summarize_capability_rows,
)
from delegata.paths import REPO_ROOT

_SCRIPT = REPO_ROOT / "scripts" / "format_capability_summary.py"


def _load_format_script():
    spec = importlib.util.spec_from_file_location("format_capability_summary", _SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


format_main = _load_format_script().main


def test_pass_one_is_mean_pass_rate_not_pass_at_k():
    """Mixed trials: pass^1=1/3, pass@k=true, pass^k=false."""
    metrics = aggregate_trial_metrics([True, False, False], trials=3)
    assert metrics["pass_rate"] == round(1 / 3, 4)
    assert metrics["pass_at_k"] is True
    assert metrics["pass_all_k"] is False

    summary = summarize_capability_rows(
        [
            {
                "id": "mixed",
                "ok": True,
                "pass_rate": metrics["pass_rate"],
                "pass_at_k": metrics["pass_at_k"],
                "pass_all_k": metrics["pass_all_k"],
                "trials_completed": 3,
            }
        ],
        trials=3,
        cost=CostTracker(max_cost_usd=0.5),
        engine="gemini",
        model="gemini-3.1-flash-lite",
        status="completed",
    )
    assert summary["pass^1"] == round(1 / 3, 4)
    assert summary["pass_rate"] == round(1 / 3, 4)
    assert summary["pass_at_k"] == 1.0
    assert summary["pass^k"] == 0.0

    extracted = extract_pass_k_metrics(summary)
    assert extracted["pass^1"] == round(1 / 3, 4)
    assert extracted["pass_at_k"] == 1.0
    assert extracted["pass^k"] == 0.0


def test_extract_pass_k_metrics_handles_missing_and_partial():
    assert extract_pass_k_metrics(None) == {
        "pass_at_k": None,
        "pass_all_k": None,
        "pass^1": None,
        "pass^k": None,
    }
    assert extract_pass_k_metrics({})["pass^k"] is None
    # pass^1 comes from pass_rate / pass^1, not from pass_at_k.
    assert extract_pass_k_metrics(
        {"pass_at_k": 1.0, "pass_rate": 0.3333, "pass^k": 0.5}
    ) == {
        "pass_at_k": 1.0,
        "pass_all_k": 0.5,
        "pass^1": 0.3333,
        "pass^k": 0.5,
    }
    assert extract_pass_k_metrics({"pass^1": 0.25, "pass_at_k": 1.0})["pass^1"] == 0.25
    # Non-finite values are ignored.
    assert extract_pass_k_metrics({"pass_rate": float("nan")})["pass^1"] is None


def test_compute_pass_k_wow_delta_no_baseline():
    current = {"pass_at_k": 0.8, "pass_all_k": 0.5, "pass^k": 0.5, "pass_rate": 0.4}
    wow = compute_pass_k_wow_delta(current, None)
    assert wow["has_previous"] is False
    assert wow["current"]["pass^k"] == 0.5
    assert wow["current"]["pass^1"] == 0.4
    assert wow["delta"]["pass^k"] is None
    assert wow["delta"]["pass^1"] is None


def test_compute_pass_k_wow_delta_with_baseline():
    current = {"pass_at_k": 1.0, "pass_all_k": 0.75, "pass_rate": 0.8}
    previous = {"pass_at_k": 0.5, "pass_all_k": 0.25, "pass_rate": 0.5}
    wow = compute_pass_k_wow_delta(current, previous)
    assert wow["has_previous"] is True
    assert wow["delta"]["pass^1"] == 0.3
    assert wow["delta"]["pass^k"] == 0.5
    assert wow["delta"]["pass_at_k"] == 0.5


def test_compute_pass_k_wow_delta_zero_cases_and_single_trial():
    # Empty suite rates are None — deltas stay None without crashing.
    wow = compute_pass_k_wow_delta(
        {"pass_at_k": None, "pass_all_k": None, "pass_rate": None, "total": 0},
        {"pass_at_k": None, "pass_all_k": None, "pass_rate": None, "total": 0},
    )
    assert wow["delta"]["pass^k"] is None
    # Single-trial: pass_rate / pass^1 and pass^k can still diverge across weeks.
    wow2 = compute_pass_k_wow_delta(
        {"pass_at_k": 1.0, "pass_all_k": 1.0, "pass_rate": 1.0, "trials": 1},
        {"pass_at_k": 1.0, "pass_all_k": 0.0, "pass_rate": 1.0, "trials": 1},
    )
    assert wow2["delta"]["pass^1"] == 0.0
    assert wow2["delta"]["pass^k"] == 1.0


def test_summarize_skips_are_not_failures():
    summary = summarize_capability_rows(
        [
            {
                "id": "ok",
                "ok": True,
                "pass_rate": 1.0,
                "pass_at_k": True,
                "pass_all_k": True,
                "trials_completed": 3,
            },
            {
                "id": "skip",
                "ok": False,
                "skipped": True,
                "skip_reason": "no_credentials",
                "pass_rate": None,
                "trials_completed": 0,
            },
            {
                "id": "fail",
                "ok": False,
                "pass_rate": 0.0,
                "pass_at_k": False,
                "pass_all_k": False,
                "trials_completed": 3,
            },
        ],
        trials=3,
        cost=CostTracker(max_cost_usd=0.5),
        engine="gemini",
        model="m",
        status="completed",
    )
    assert summary["ok"] == 1
    assert summary["failed"] == 1
    assert summary["skipped"] == 1
    assert summary["total"] == 3


def test_format_capability_step_summary_includes_wow_and_layers():
    current = {
        "status": "completed",
        "engine": "gemini",
        "model": "gemini-3.1-flash-lite",
        "trials": 3,
        "cost_usd": 0.01,
        "max_cost_usd": 0.5,
        "budget_hit": False,
        "tokens_input": 10,
        "tokens_output": 5,
        "ok": 1,
        "failed": 0,
        "skipped": 1,
        "total": 2,
        "pass_rate": 0.5,
        "pass^1": 0.5,
        "pass_at_k": 1.0,
        "pass_all_k": 0.5,
        "cases": [
            {
                "id": "c-outcome",
                "layer": "outcome",
                "ok": True,
                "pass_rate": 1.0,
                "pass_at_k": True,
                "pass_all_k": True,
                "trials_completed": 3,
            },
            {
                "id": "c-skip",
                "layer": "critic",
                "skipped": True,
                "skip_reason": "no_credentials",
            },
        ],
    }
    previous = {"pass_at_k": 0.25, "pass_all_k": 0.25, "pass_rate": 0.25}
    text = format_capability_step_summary(current, previous=previous)
    assert "pass^1" in text
    assert "pass^k" in text
    assert "vs prior week" in text
    assert "0 failed, 1 skipped" in text
    assert "c-outcome" in text
    assert "outcome" in text
    assert "no_credentials" in text

    no_prev = format_capability_step_summary(current, previous=None)
    assert "no prior week baseline" in no_prev

    missing = format_capability_step_summary(None)
    assert "No `capability-results.json`" in missing


def test_format_capability_summary_script(tmp_path: Path):
    current = tmp_path / "capability-results.json"
    previous = tmp_path / "prior.json"
    out = tmp_path / "summary.md"
    current.write_text(
        json.dumps(
            {
                "status": "completed",
                "engine": "gemini",
                "model": "m",
                "trials": 1,
                "cost_usd": 0.0,
                "max_cost_usd": 0.5,
                "budget_hit": False,
                "tokens_input": 0,
                "tokens_output": 0,
                "ok": 0,
                "failed": 0,
                "skipped": 0,
                "total": 0,
                "pass_at_k": None,
                "pass_all_k": None,
                "pass_rate": None,
                "cases": [],
            }
        ),
        encoding="utf-8",
    )
    previous.write_text(
        json.dumps({"pass_at_k": 1.0, "pass_all_k": 1.0, "pass_rate": 1.0}),
        encoding="utf-8",
    )
    assert (
        format_main([str(current), "--previous", str(previous), "--output", str(out)])
        == 0
    )
    text = out.read_text(encoding="utf-8")
    assert "Capability eval results" in text
    # Empty current suite → delta n/a, still renders.
    assert "pass^k" in text

    # Missing previous path is fine.
    assert format_main([str(current), "--previous", "", "--output", str(out)]) == 0
