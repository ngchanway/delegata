"""Week-over-week pass^k summary helpers for the weekly capability workflow."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

from delegata.eval import (
    compute_pass_k_wow_delta,
    extract_pass_k_metrics,
    format_capability_step_summary,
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


def test_extract_pass_k_metrics_handles_missing_and_partial():
    assert extract_pass_k_metrics(None) == {
        "pass_at_k": None,
        "pass_all_k": None,
        "pass^1": None,
        "pass^k": None,
    }
    assert extract_pass_k_metrics({})["pass^k"] is None
    assert extract_pass_k_metrics({"pass_at_k": 1.0, "pass^k": 0.5}) == {
        "pass_at_k": 1.0,
        "pass_all_k": 0.5,
        "pass^1": 1.0,
        "pass^k": 0.5,
    }
    # Non-finite values are ignored.
    assert extract_pass_k_metrics({"pass_at_k": float("nan")})["pass^1"] is None


def test_compute_pass_k_wow_delta_no_baseline():
    current = {"pass_at_k": 0.8, "pass_all_k": 0.5, "pass^k": 0.5}
    wow = compute_pass_k_wow_delta(current, None)
    assert wow["has_previous"] is False
    assert wow["current"]["pass^k"] == 0.5
    assert wow["delta"]["pass^k"] is None
    assert wow["delta"]["pass^1"] is None


def test_compute_pass_k_wow_delta_with_baseline():
    current = {"pass_at_k": 1.0, "pass_all_k": 0.75}
    previous = {"pass_at_k": 0.5, "pass_all_k": 0.25}
    wow = compute_pass_k_wow_delta(current, previous)
    assert wow["has_previous"] is True
    assert wow["delta"]["pass^1"] == 0.5
    assert wow["delta"]["pass^k"] == 0.5


def test_compute_pass_k_wow_delta_zero_cases_and_single_trial():
    # Empty suite rates are None — deltas stay None without crashing.
    wow = compute_pass_k_wow_delta(
        {"pass_at_k": None, "pass_all_k": None, "total": 0},
        {"pass_at_k": None, "pass_all_k": None, "total": 0},
    )
    assert wow["delta"]["pass^k"] is None
    # Single-trial: pass@k and pass^k coincide.
    wow2 = compute_pass_k_wow_delta(
        {"pass_at_k": 1.0, "pass_all_k": 1.0, "trials": 1},
        {"pass_at_k": 1.0, "pass_all_k": 0.0, "trials": 1},
    )
    assert wow2["delta"]["pass^1"] == 0.0
    assert wow2["delta"]["pass^k"] == 1.0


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
        "total": 2,
        "pass_rate": 0.5,
        "pass_at_k": 0.5,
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
    previous = {"pass_at_k": 0.25, "pass_all_k": 0.25}
    text = format_capability_step_summary(current, previous=previous)
    assert "pass^1" in text
    assert "pass^k" in text
    assert "vs prior week" in text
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
                "total": 0,
                "pass_at_k": None,
                "pass_all_k": None,
                "cases": [],
            }
        ),
        encoding="utf-8",
    )
    previous.write_text(
        json.dumps({"pass_at_k": 1.0, "pass_all_k": 1.0}), encoding="utf-8"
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
