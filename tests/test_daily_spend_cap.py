"""Fail-closed daemon max_daily_cost_usd enforcement."""

from datetime import UTC, datetime

import pytest
import yaml
from click.testing import CliRunner
from delegata.cli.commands.policy import validate as policy_validate_cmd
from delegata.daemon import check_daily_spend_cap
from delegata.policy import (
    daemon_spend_policy,
    load_policy_rules,
    validate_policy_rules,
)
from delegata.traces import (
    DailySpendCorrupt,
    Span,
    append_span,
    sum_daily_trace_spend_usd,
    utc_day,
)


def _write_rules(tmp_paths, *, max_daily_cost_usd):
    rules = {
        "type_inference": {
            "code": ["fix"],
            "knowledge": ["research"],
            "ops": ["email"],
        },
        "default_type": "knowledge",
        "approval": {
            "required_types": ["ops"],
            "external_action_keywords": ["email"],
        },
        "status_after_success": {"done": [{"type": "knowledge", "approval": "auto"}]},
        "auto_done": [],
        "critic": {
            "mode": "unreviewed",
            "max_daily_usd": 0.50,
            "timeout_seconds": 60,
        },
        "max_daily_cost_usd": max_daily_cost_usd,
    }
    path = tmp_paths / "policies" / "rules.yaml"
    path.write_text(yaml.safe_dump(rules), encoding="utf-8")
    return path


def _span_today(*, cost: float, session: str = "s1", name: str = "run") -> Span:
    day = utc_day()
    return Span(
        session_id=session,
        span_id=f"{session}-{name}",
        kind="subagent",
        name=name,
        started=f"{day}T12:00:00+00:00",
        cost_usd=cost,
    )


def test_daemon_spend_policy_disabled_when_null(tmp_paths):
    _write_rules(tmp_paths, max_daily_cost_usd=None)
    policy = daemon_spend_policy()
    assert policy.max_daily_cost_usd is None
    assert policy.invalid is False
    gate = check_daily_spend_cap(policy=policy)
    assert gate.allowed is True


def test_daemon_spend_policy_disabled_when_omitted(tmp_paths):
    _write_rules(tmp_paths, max_daily_cost_usd=None)
    # Rewrite without the key entirely.
    rules = load_policy_rules()
    rules.pop("max_daily_cost_usd", None)
    (tmp_paths / "policies" / "rules.yaml").write_text(
        yaml.safe_dump(rules), encoding="utf-8"
    )
    policy = daemon_spend_policy()
    assert policy.max_daily_cost_usd is None
    assert check_daily_spend_cap(policy=policy).allowed is True


def test_under_cap_allows_runs(tmp_paths):
    _write_rules(tmp_paths, max_daily_cost_usd=1.0)
    append_span(_span_today(cost=0.25))
    gate = check_daily_spend_cap()
    assert gate.allowed is True
    assert gate.spent_usd == pytest.approx(0.25)
    assert gate.cap_usd == 1.0


def test_at_cap_blocks_runs(tmp_paths):
    _write_rules(tmp_paths, max_daily_cost_usd=0.5)
    append_span(_span_today(cost=0.5))
    gate = check_daily_spend_cap()
    assert gate.allowed is False
    assert "max_daily_cost_usd reached" in gate.reason
    assert gate.spent_usd == pytest.approx(0.5)


def test_over_cap_blocks_runs(tmp_paths):
    _write_rules(tmp_paths, max_daily_cost_usd=0.5)
    append_span(_span_today(cost=0.4, name="a"))
    append_span(_span_today(cost=0.2, name="b"))
    gate = check_daily_spend_cap()
    assert gate.allowed is False
    assert gate.spent_usd == pytest.approx(0.6)


def test_zero_cap_blocks_any_spend(tmp_paths):
    _write_rules(tmp_paths, max_daily_cost_usd=0)
    append_span(_span_today(cost=0.0, name="zero"))
    # Spend == 0 and cap == 0 → reached (>=).
    gate = check_daily_spend_cap()
    assert gate.allowed is False


def test_invalid_negative_cap_fails_validate_and_blocks(tmp_paths):
    _write_rules(tmp_paths, max_daily_cost_usd=-1)
    problems = validate_policy_rules()
    assert any("max_daily_cost_usd" in p for p in problems)
    policy = daemon_spend_policy()
    assert policy.invalid is True
    gate = check_daily_spend_cap(policy=policy)
    assert gate.allowed is False
    assert "invalid" in gate.reason


def test_invalid_non_number_cap_blocks(tmp_paths):
    _write_rules(tmp_paths, max_daily_cost_usd="lots")
    policy = daemon_spend_policy()
    assert policy.invalid is True
    assert check_daily_spend_cap(policy=policy).allowed is False


def test_corrupt_trace_line_fails_closed(tmp_paths):
    _write_rules(tmp_paths, max_daily_cost_usd=5.0)
    traces = tmp_paths / "traces"
    traces.mkdir(exist_ok=True)
    (traces / "bad.jsonl").write_text("{not-json\n", encoding="utf-8")
    with pytest.raises(DailySpendCorrupt, match="corrupt trace line"):
        sum_daily_trace_spend_usd()
    gate = check_daily_spend_cap()
    assert gate.allowed is False
    assert "unreadable" in gate.reason or "corrupt" in gate.reason


def test_corrupt_cost_usd_fails_closed(tmp_paths):
    _write_rules(tmp_paths, max_daily_cost_usd=5.0)
    traces = tmp_paths / "traces"
    traces.mkdir(exist_ok=True)
    day = utc_day()
    (traces / "bad-cost.jsonl").write_text(
        '{"session_id":"s","span_id":"1","kind":"eval","name":"x",'
        f'"started":"{day}T01:00:00+00:00","cost_usd":"nope"}}\n',
        encoding="utf-8",
    )
    gate = check_daily_spend_cap()
    assert gate.allowed is False


def test_old_spans_without_cache_fields_still_sum(tmp_paths):
    """Backwards-compatible JSONL rows (no cache_* keys) still count cost."""
    _write_rules(tmp_paths, max_daily_cost_usd=10.0)
    traces = tmp_paths / "traces"
    traces.mkdir(exist_ok=True)
    day = utc_day()
    (traces / "legacy.jsonl").write_text(
        '{"session_id":"legacy","span_id":"1","kind":"subagent","name":"w",'
        f'"started":"{day}T08:00:00+00:00","tokens_input":1,"tokens_output":1,'
        '"cost_usd":1.25}\n',
        encoding="utf-8",
    )
    assert sum_daily_trace_spend_usd() == pytest.approx(1.25)
    assert check_daily_spend_cap().allowed is True


def test_policy_validate_cli_accepts_null_cap(tmp_paths):
    _write_rules(tmp_paths, max_daily_cost_usd=None)
    runner = CliRunner()
    result = runner.invoke(policy_validate_cmd)
    assert result.exit_code == 0, result.output


def test_utc_day_boundary_documented():
    # Smoke: helper returns ISO date and uses UTC.
    assert utc_day(now=datetime(2026, 1, 2, 23, 0, tzinfo=UTC)) == "2026-01-02"
