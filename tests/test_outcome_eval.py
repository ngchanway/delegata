"""Outcome-layer grader: pass/fail/timeout/invalid spec and temp cleanup."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from click.testing import CliRunner
from delegata.cli.main import main as cli_main
from delegata.eval import (
    evaluate_outcome,
    load_golden_cases,
    run_capability_suite,
    run_golden_suite,
)
from delegata.outcome_eval import (
    CAPTURE_TRUNCATION_MARKER,
    MAX_CAPTURE_BYTES,
    MAX_OUTCOME_TIMEOUT_SECONDS,
    OUTCOME_ERROR_FAILED,
    OUTCOME_ERROR_INVALID,
    OUTCOME_ERROR_TIMEOUT,
    OutcomeSpecError,
    _decode_capped,
    outcome_scrubbed_environ,
    run_outcome_check,
    validate_outcome_spec,
)


def test_validate_outcome_spec_requires_check_command():
    with pytest.raises(OutcomeSpecError, match="check"):
        validate_outcome_spec({})
    with pytest.raises(OutcomeSpecError, match="command"):
        validate_outcome_spec({"check": {}})


def test_validate_rejects_absolute_and_parent_paths():
    with pytest.raises(OutcomeSpecError, match="relative"):
        validate_outcome_spec(
            {"files": {"/tmp/x": "no"}, "check": {"command": ["true"]}}
        )
    with pytest.raises(OutcomeSpecError, match="relative"):
        validate_outcome_spec({"files": {"../x": "no"}, "check": {"command": ["true"]}})


def test_outcome_check_pass_with_file_assertion():
    result = run_outcome_check(
        {
            "files": {"a.txt": "hello\n"},
            "check": {
                "command": [
                    "python",
                    "-c",
                    "from pathlib import Path; "
                    "assert Path('a.txt').read_text() == 'hello\\n'; "
                    "Path('b.txt').write_text('ok'); print('PASS')",
                ],
                "expect_exit_code": 0,
                "expect_stdout_contains": "PASS",
                "expect_files": [{"path": "b.txt", "contains": "ok"}],
            },
        }
    )
    assert result["passed"] is True
    assert result["error_class"] is None


def test_outcome_check_nonzero_exit_fails_closed():
    result = run_outcome_check(
        {
            "check": {
                "command": ["python", "-c", "raise SystemExit(2)"],
                "expect_exit_code": 0,
            }
        }
    )
    assert result["passed"] is False
    assert result["error_class"] == OUTCOME_ERROR_FAILED
    assert any("exit code" in f for f in result["failures"])


def test_outcome_check_timeout_kills_and_fails():
    result = run_outcome_check(
        {
            "check": {
                "command": ["python", "-c", "import time; time.sleep(30)"],
                "timeout_seconds": 0.3,
            }
        }
    )
    assert result["passed"] is False
    assert result["error_class"] == OUTCOME_ERROR_TIMEOUT


def test_outcome_timeout_above_cap_fails_closed():
    with pytest.raises(OutcomeSpecError, match="<= 300"):
        validate_outcome_spec(
            {
                "check": {
                    "command": ["true"],
                    "timeout_seconds": MAX_OUTCOME_TIMEOUT_SECONDS + 1,
                }
            }
        )
    result = run_outcome_check(
        {
            "check": {
                "command": ["true"],
                "timeout_seconds": MAX_OUTCOME_TIMEOUT_SECONDS + 50,
            }
        }
    )
    assert result["passed"] is False
    assert result["error_class"] == OUTCOME_ERROR_INVALID


def test_outcome_denied_command_fails_closed_before_spawn():
    result = run_outcome_check(
        {
            "check": {
                "command": ["bash", "-c", "rm -rf /tmp/delegata-outcome-deny-test"],
            }
        }
    )
    assert result["passed"] is False
    assert result["error_class"] == OUTCOME_ERROR_INVALID
    assert any(
        "sandbox" in f.lower() or "denied" in f.lower() for f in result["failures"]
    )


def test_outcome_stdout_cap_truncates():
    oversized = b"x" * (MAX_CAPTURE_BYTES + 100)
    text = _decode_capped(oversized)
    assert len(text.encode("utf-8")) <= MAX_CAPTURE_BYTES + len(
        CAPTURE_TRUNCATION_MARKER.encode("utf-8")
    )
    assert CAPTURE_TRUNCATION_MARKER in text


def test_outcome_check_invalid_spec_fails_closed():
    result = run_outcome_check({"check": {"command": []}})
    assert result["passed"] is False
    assert result["error_class"] == OUTCOME_ERROR_INVALID


def test_outcome_temp_dir_cleaned_even_on_failure(tmp_path, monkeypatch):
    created: list[Path] = []
    real_mkdtemp = __import__("tempfile").mkdtemp

    def tracking_mkdtemp(*args, **kwargs):
        path = real_mkdtemp(*args, **kwargs)
        created.append(Path(path))
        return path

    monkeypatch.setattr("delegata.outcome_eval.tempfile.mkdtemp", tracking_mkdtemp)
    result = run_outcome_check(
        {
            "check": {
                "command": ["python", "-c", "raise SystemExit(1)"],
            }
        }
    )
    assert result["passed"] is False
    assert created, "expected a temp dir to be created"
    for path in created:
        assert not path.exists(), f"temp dir leaked: {path}"


def test_outcome_git_worktree_stays_inside_temp(tmp_path, monkeypatch):
    """Worktree setup must not touch the real repository working tree."""
    repo_root = Path.cwd()
    before = (
        __import__("subprocess")
        .run(
            ["git", "status", "--porcelain"],
            cwd=repo_root,
            capture_output=True,
            text=True,
            check=True,
        )
        .stdout
    )

    result = run_outcome_check(
        {
            "files": {"tracked.txt": "v1\n"},
            "git": {"init": True, "commit": True, "worktree": True},
            "check": {
                "command": [
                    "python",
                    "-c",
                    "from pathlib import Path; "
                    "assert Path('tracked.txt').read_text() == 'v1\\n'; "
                    "print('WT_OK')",
                ],
                "expect_stdout_contains": "WT_OK",
            },
        }
    )
    assert result["passed"] is True
    after = (
        __import__("subprocess")
        .run(
            ["git", "status", "--porcelain"],
            cwd=repo_root,
            capture_output=True,
            text=True,
            check=True,
        )
        .stdout
    )
    assert before == after


def test_outcome_scrubbed_env_drops_secrets(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "secret-value")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "secret-value")
    env = outcome_scrubbed_environ(temp_dir="/tmp/delegata-outcome-test")
    assert "GEMINI_API_KEY" not in env
    assert "ANTHROPIC_API_KEY" not in env
    assert "PATH" in env


def test_evaluate_outcome_maps_error_class():
    verdict = evaluate_outcome(
        {
            "outcome": {
                "check": {
                    "command": ["python", "-c", "raise SystemExit(9)"],
                }
            }
        }
    )
    assert verdict.passed is False
    assert verdict.layer == "outcome"
    assert verdict.error_class == OUTCOME_ERROR_FAILED


def test_shipped_regression_outcome_cases_pass():
    rows = {row["id"]: row for row in run_golden_suite("regression")}
    assert rows["outcome-check-pass"]["ok"] is True
    assert rows["outcome-check-expect-fail"]["ok"] is True
    assert rows["outcome-check-expect-fail"]["error_class"] == OUTCOME_ERROR_FAILED


def test_shipped_capability_includes_outcome_and_critic_layers():
    cases = load_golden_cases("capability")
    assert 12 <= len(cases) <= 15
    layers = {case["layer"] for case in cases}
    assert layers == {"critic", "outcome"}
    outcome_ids = {case["id"] for case in cases if case["layer"] == "outcome"}
    assert "capability-outcome-file-pass" in outcome_ids
    assert "capability-approval-gate" in outcome_ids
    assert "capability-sandbox-deny" in outcome_ids
    assert "capability-spend-cap" in outcome_ids
    assert "capability-routing-triage" in outcome_ids


def test_capability_suite_grades_outcome_offline_without_credentials(monkeypatch):
    """Outcome cases pass with $0 spend when no live critic credentials exist."""
    monkeypatch.setattr("delegata.engines.selector.is_gemini_available", lambda: False)
    monkeypatch.setattr("delegata.engines.selector.is_claude_available", lambda: False)
    monkeypatch.setattr("delegata.engines.selector.is_openai_available", lambda: False)
    summary = run_capability_suite(trials=2, max_cost_usd=0.50)
    assert summary["cost_usd"] == 0.0
    outcome_rows = [row for row in summary["cases"] if row.get("layer") == "outcome"]
    assert outcome_rows
    assert all(row["ok"] for row in outcome_rows)
    critic_rows = [row for row in summary["cases"] if row.get("layer") == "critic"]
    assert critic_rows
    # Without credentials, critic cases are skipped rather than calling a paid API.
    assert all(row.get("skipped") for row in critic_rows)
    assert all(row.get("skip_reason") == "no_credentials" for row in critic_rows)
    assert summary["skipped"] == len(critic_rows)
    assert summary["failed"] == 0
    assert summary["ok"] == len(outcome_rows)


def test_capability_cli_offline_outcome_cases(monkeypatch):
    monkeypatch.setattr("delegata.engines.selector.is_gemini_available", lambda: False)
    monkeypatch.setattr("delegata.engines.selector.is_claude_available", lambda: False)
    monkeypatch.setattr("delegata.engines.selector.is_openai_available", lambda: False)
    result = CliRunner().invoke(cli_main, ["eval", "run", "--suite", "capability"])
    assert result.exit_code == 0, result.output
    assert "capability-outcome-file-pass" in result.output
    assert "Capability suite is tracked only" in result.output


def test_malformed_outcome_case_fails_load(tmp_paths):
    path = tmp_paths / "evals" / "golden" / "bad-outcome.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        yaml.safe_dump(
            {
                "id": "bad-outcome",
                "suite": "regression",
                "layer": "outcome",
                "expect_pass": True,
                # missing outcome block
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(Exception, match="outcome"):
        load_golden_cases("regression")
