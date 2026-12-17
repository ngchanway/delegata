"""OTLP JSON export for traces (GenAI semantic conventions, stdlib only)."""

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner
from delegata.cli.commands.evalcmd import traces as traces_group
from delegata.traces import (
    Span,
    append_span,
    export_otlp_json,
    list_spans,
    span_to_otlp,
)


def _attrs(otlp_span: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    attributes = otlp_span.get("attributes") or []
    assert isinstance(attributes, list)
    for item in attributes:
        assert isinstance(item, dict)
        key = item["key"]
        value = item["value"]
        assert isinstance(value, dict)
        if "stringValue" in value:
            out[key] = value["stringValue"]
        elif "intValue" in value:
            out[key] = int(value["intValue"])
        elif "doubleValue" in value:
            out[key] = value["doubleValue"]
        elif "boolValue" in value:
            out[key] = value["boolValue"]
    return out


def test_export_empty_traces(tmp_paths):
    payload = export_otlp_json()
    assert "resourceSpans" in payload
    spans = payload["resourceSpans"][0]["scopeSpans"][0]["spans"]
    assert spans == []


def test_otlp_genai_attribute_names_and_cache_tokens(tmp_paths):
    span = Span(
        session_id="sess-1",
        span_id="abc123",
        kind="clone_turn",
        name="user_turn",
        status="ok",
        started="2026-06-01T12:00:00+00:00",
        duration_ms=1500,
        tokens_input=10,
        tokens_output=5,
        cache_creation_input_tokens=100,
        cache_read_input_tokens=50,
        cost_usd=0.01,
        extra={"engine": "claude", "model": "claude-sonnet-5-5"},
    )
    otlp = span_to_otlp(span)
    attrs = _attrs(otlp)
    assert attrs["gen_ai.operation.name"] == "chat"
    assert attrs["gen_ai.provider.name"] == "anthropic"
    assert attrs["gen_ai.request.model"] == "claude-sonnet-5-5"
    assert attrs["gen_ai.conversation.id"] == "sess-1"
    # Anthropic input_tokens excludes cache; OTel total MUST include them.
    assert attrs["gen_ai.usage.input_tokens"] == 10 + 100 + 50
    assert attrs["gen_ai.usage.output_tokens"] == 5
    assert attrs["gen_ai.usage.cache_creation.input_tokens"] == 100
    assert attrs["gen_ai.usage.cache_read.input_tokens"] == 50
    assert otlp["kind"] == 3
    assert otlp["status"]["code"] == 1
    assert "claude-sonnet-5-5" in otlp["name"]


def test_otlp_error_span(tmp_paths):
    span = Span(
        session_id="sess-err",
        span_id="e1",
        kind="clone_turn",
        name="cost_ceiling",
        status="error",
        error_class="cost_overrun",
        detail="Session cost ceiling reached",
        started="2026-06-01T12:00:00+00:00",
    )
    otlp = span_to_otlp(span)
    attrs = _attrs(otlp)
    assert otlp["status"]["code"] == 2
    assert attrs["error.type"] == "cost_overrun"


def test_otlp_redacts_secret_extra_keys(tmp_paths):
    span = Span(
        session_id="sess-sec",
        span_id="s1",
        kind="clone_turn",
        name="user_turn",
        started="2026-06-01T12:00:00+00:00",
        detail="Authorization: Bearer sk-secret-value-here",
        extra={
            "api_key": "sk-should-not-export",
            "model": "claude-sonnet-5-5",
            "engine": "claude",
        },
    )
    otlp = span_to_otlp(span)
    attrs = _attrs(otlp)
    blob = json.dumps(otlp)
    assert "sk-should-not-export" not in blob
    assert "sk-secret-value-here" not in blob
    assert "[redacted]" in attrs.get("delegata.detail", "") or "Bearer" not in blob
    assert attrs["gen_ai.request.model"] == "claude-sonnet-5-5"


def test_otlp_scrubs_secret_values_under_innocent_extra_keys(tmp_paths):
    span = Span(
        session_id="sess-note",
        span_id="n1",
        kind="clone_turn",
        name="user_turn",
        started="2026-06-01T12:00:00+00:00",
        extra={
            "note": "token sk-ant-api03-ABCDEFGHIJKLMNOPQRSTUVWX",
            "engine": "claude",
            "model": "claude-sonnet-5-5",
        },
    )
    otlp = span_to_otlp(span)
    blob = json.dumps(otlp)
    assert "sk-ant-api03-ABCDEFGHIJKLMNOPQRSTUVWX" not in blob
    assert "[redacted]" in blob


def test_otlp_tool_span_is_internal_without_usage(tmp_paths):
    span = Span(
        session_id="sess-tool",
        span_id="t1",
        kind="tool",
        name="list_tasks",
        started="2026-06-01T12:00:00+00:00",
        tokens_input=100,
        tokens_output=20,
        cache_creation_input_tokens=50,
        cache_read_input_tokens=10,
        extra={"engine": "claude", "model": "claude-sonnet-5-5"},
    )
    otlp = span_to_otlp(span)
    attrs = _attrs(otlp)
    assert otlp["kind"] == 1  # SPAN_KIND_INTERNAL
    assert otlp["name"] == "execute_tool list_tasks"
    assert attrs["gen_ai.operation.name"] == "execute_tool"
    assert attrs["gen_ai.tool.name"] == "list_tasks"
    assert "gen_ai.usage.input_tokens" not in attrs
    assert "gen_ai.usage.output_tokens" not in attrs
    assert "gen_ai.usage.cache_creation.input_tokens" not in attrs
    assert "gen_ai.usage.cache_read.input_tokens" not in attrs
    assert "gen_ai.request.model" not in attrs


def test_otlp_tool_span_without_name(tmp_paths):
    span = Span(
        session_id="sess-tool2",
        span_id="t2",
        kind="tool",
        name="",
        started="2026-06-01T12:00:00+00:00",
    )
    otlp = span_to_otlp(span)
    assert otlp["name"] == "execute_tool"
    assert otlp["kind"] == 1


def test_list_spans_loads_legacy_rows_without_cache_fields(tmp_paths):
    traces = tmp_paths / "traces"
    traces.mkdir(exist_ok=True)
    (traces / "old.jsonl").write_text(
        '{"session_id":"old","span_id":"1","kind":"eval","name":"case",'
        '"status":"ok","tokens_input":2,"tokens_output":3,"cost_usd":0.0}\n',
        encoding="utf-8",
    )
    spans = list_spans(session_id="old")
    assert len(spans) == 1
    assert spans[0].cache_creation_input_tokens == 0
    assert spans[0].cache_read_input_tokens == 0


def test_export_filters_since_and_task(tmp_paths):
    append_span(
        Span(
            session_id="keep",
            span_id="1",
            kind="subagent",
            name="worker",
            started="2026-06-10T12:00:00+00:00",
            extra={"task_id": "task-abc"},
        )
    )
    append_span(
        Span(
            session_id="drop",
            span_id="2",
            kind="subagent",
            name="worker",
            started="2026-01-01T12:00:00+00:00",
            extra={"task_id": "task-abc"},
        )
    )
    payload = export_otlp_json(
        since=datetime(2026, 6, 1, tzinfo=UTC),
        task_id="task-abc",
    )
    spans = payload["resourceSpans"][0]["scopeSpans"][0]["spans"]
    assert len(spans) == 1
    assert _attrs(spans[0])["gen_ai.conversation.id"] == "keep"


def test_traces_export_cli_stdout_and_output_file(tmp_paths):
    append_span(
        Span(
            session_id="cli-sess",
            span_id="1",
            kind="eval",
            name="case",
            started="2026-06-01T00:00:00+00:00",
            tokens_input=1,
            tokens_output=1,
        )
    )
    runner = CliRunner()
    result = runner.invoke(
        traces_group, ["export", "--otlp-json", "--session", "cli-sess"]
    )
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["resourceSpans"][0]["scopeSpans"][0]["spans"]

    out = Path(tmp_paths) / "out" / "otlp.json"
    result2 = runner.invoke(
        traces_group,
        ["export", "--otlp-json", "--session", "cli-sess", "--output", str(out)],
    )
    assert result2.exit_code == 0, result2.output
    assert out.is_file()
    loaded = json.loads(out.read_text(encoding="utf-8"))
    assert "resourceSpans" in loaded


def test_traces_export_requires_otlp_flag(tmp_paths):
    runner = CliRunner()
    result = runner.invoke(traces_group, ["export"])
    assert result.exit_code != 0


def test_traces_export_invalid_since_is_usage_error(tmp_paths):
    runner = CliRunner()
    result = runner.invoke(
        traces_group, ["export", "--otlp-json", "--since", "not-a-date"]
    )
    assert result.exit_code != 0
    assert "Invalid" in result.output or "invalid" in result.output
    assert "Traceback" not in result.output


def test_export_status_filter(tmp_paths):
    append_span(
        Span(
            session_id="st",
            span_id="1",
            kind="eval",
            name="ok",
            status="ok",
            started="2026-06-01T00:00:00+00:00",
        )
    )
    append_span(
        Span(
            session_id="st",
            span_id="2",
            kind="eval",
            name="bad",
            status="error",
            error_class="worker_error",
            started="2026-06-01T00:00:00+00:00",
        )
    )
    payload = export_otlp_json(session_id="st", status="error")
    spans = payload["resourceSpans"][0]["scopeSpans"][0]["spans"]
    assert len(spans) == 1
    assert spans[0]["status"]["code"] == 2


def test_parse_since_rejects_empty():
    from delegata.traces import parse_since

    with pytest.raises(ValueError, match="empty"):
        parse_since("   ")


def test_utc_day_and_naive_started(tmp_paths):
    from delegata.traces import _parse_span_started, utc_day

    assert utc_day(now=datetime(2026, 3, 4, 1, 2, 3, tzinfo=UTC)) == "2026-03-04"
    naive = _parse_span_started("2026-03-04T12:00:00")
    assert naive is not None
    assert naive.tzinfo is not None
    assert _parse_span_started("not-a-timestamp") is None
