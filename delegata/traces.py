"""Span-level traces for clone sessions, tools, subagents, and evals."""

from __future__ import annotations

import json
import math
import re
import uuid
from dataclasses import asdict, dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

from .notify import scrub
from .paths import PATHS

FAILURE_CLASSES = (
    "routing_miss",
    "brief_too_vague",
    "schema_invalid",
    "policy_attempt",
    "worker_error",
    "quality_fail",
    "user_reject",
    "cost_overrun",
    "critic_unavailable",
)

# Keys that must never appear in OTLP export attributes (credentials / secrets).
_SECRET_EXTRA_KEYS = frozenset(
    {
        "api_key",
        "apikey",
        "authorization",
        "auth",
        "bearer",
        "password",
        "secret",
        "token",
        "credential",
        "credentials",
    }
)
_SECRET_KEY_RE = re.compile(
    r"(?i)(api[_-]?key|authorization|bearer|password|secret|token|credential)"
)


@dataclass
class Span:
    session_id: str
    span_id: str
    kind: str  # clone_turn | tool | subagent | critic | eval | label
    name: str
    status: str = "ok"  # ok | error
    parent_id: str | None = None
    started: str = ""
    duration_ms: int = 0
    tokens_input: int = 0
    tokens_output: int = 0
    # Anthropic cache accounting; default 0 keeps old JSONL rows loadable.
    cache_creation_input_tokens: int = 0
    cache_read_input_tokens: int = 0
    cost_usd: float = 0.0
    error_class: str | None = None
    detail: str = ""
    extra: dict[str, Any] = field(default_factory=dict)


class DailySpendCorrupt(Exception):
    """Trace spend state is unreadable or malformed — fail closed."""


# Kinds counted toward daemon ``max_daily_cost_usd``. ``run`` is written by
# ``write_run_log`` for every ``run_task``. ``subagent`` / ``tool`` are excluded
# so the same task run is not double-counted when a spawn also logs a span.
DAILY_SPEND_KINDS = frozenset({"run", "clone_turn", "critic", "eval"})


def traces_dir() -> Path:
    PATHS.traces.mkdir(parents=True, exist_ok=True)
    return PATHS.traces


def new_span_id() -> str:
    return uuid.uuid4().hex[:12]


def new_session_id() -> str:
    stamp = datetime.now().strftime("%Y%m%dT%H%M%S")
    return f"{stamp}-{uuid.uuid4().hex[:6]}"


def append_span(span: Span) -> Path:
    if not span.started:
        span.started = datetime.now().isoformat(timespec="seconds")
    path = traces_dir() / f"{span.session_id}.jsonl"
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(asdict(span), default=str) + "\n")
    return path


def _coerce_int(value: object, *, default: int = 0) -> int:
    if value is None:
        return default
    if isinstance(value, bool):
        return default
    if isinstance(value, int):
        return value
    if isinstance(value, float) and math.isfinite(value):
        return int(value)
    if isinstance(value, str):
        try:
            return int(value)
        except ValueError:
            return default
    return default


def _coerce_float(value: object, *, default: float = 0.0) -> float:
    if value is None:
        return default
    if isinstance(value, bool):
        return default
    if isinstance(value, (int, float)) and math.isfinite(float(value)):
        return float(value)
    if isinstance(value, str):
        try:
            parsed = float(value)
        except ValueError:
            return default
        if math.isfinite(parsed):
            return parsed
    return default


def _span_from_dict(data: dict[str, Any]) -> Span:
    """Build a Span from a JSON object; unknown keys are ignored via defaults."""
    extra = data.get("extra") or {}
    if not isinstance(extra, dict):
        extra = {}
    return Span(
        session_id=str(data.get("session_id") or ""),
        span_id=str(data.get("span_id") or ""),
        kind=str(data.get("kind") or ""),
        name=str(data.get("name") or ""),
        status=str(data.get("status") or "ok"),
        parent_id=data.get("parent_id"),
        started=str(data.get("started") or ""),
        duration_ms=_coerce_int(data.get("duration_ms")),
        tokens_input=_coerce_int(data.get("tokens_input")),
        tokens_output=_coerce_int(data.get("tokens_output")),
        cache_creation_input_tokens=_coerce_int(
            data.get("cache_creation_input_tokens")
        ),
        cache_read_input_tokens=_coerce_int(data.get("cache_read_input_tokens")),
        cost_usd=_coerce_float(data.get("cost_usd")),
        error_class=data.get("error_class"),
        detail=str(data.get("detail") or ""),
        extra=extra,
    )


def list_spans(session_id: str | None = None, status: str | None = None) -> list[Span]:
    directory = traces_dir()
    paths = (
        [directory / f"{session_id}.jsonl"]
        if session_id
        else sorted(directory.glob("*.jsonl"), reverse=True)
    )
    spans: list[Span] = []
    for path in paths:
        if not path.exists() or path.name.startswith("."):
            continue
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                data = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(data, dict):
                continue
            try:
                span = _span_from_dict(data)
            except (TypeError, ValueError):
                continue
            if status and span.status != status:
                continue
            spans.append(span)
    return spans


def summarize_failures(spans: list[Span] | None = None) -> dict[str, int]:
    spans = spans if spans is not None else list_spans()
    counts: dict[str, int] = {}
    for span in spans:
        if span.error_class:
            counts[span.error_class] = counts.get(span.error_class, 0) + 1
    return counts


def pass_rate(spans: list[Span] | None = None) -> float | None:
    spans = spans if spans is not None else list_spans()
    judged = [s for s in spans if s.kind in ("eval", "critic", "subagent") and s.status]
    if not judged:
        return None
    ok = sum(1 for s in judged if s.status == "ok")
    return ok / len(judged)


def utc_day(*, now: datetime | None = None) -> str:
    """UTC calendar day (YYYY-MM-DD) used for daemon daily spend caps."""
    moment = now if now is not None else datetime.now(tz=UTC)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    else:
        moment = moment.astimezone(UTC)
    return moment.date().isoformat()


def _parse_span_started(started: str) -> datetime | None:
    raw = (started or "").strip()
    if not raw:
        return None
    try:
        # Support both timezone-aware and naive ISO timestamps.
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        # Naive timestamps are treated as local wall time, then converted to UTC
        # so the day boundary is still the documented UTC calendar day.
        parsed = parsed.astimezone()
    return parsed.astimezone(UTC)


def _span_on_utc_day(span: Span, day: str) -> bool:
    started = _parse_span_started(span.started)
    if started is None:
        return False
    return started.date().isoformat() == day


def sum_daily_trace_spend_usd(
    *,
    day: str | None = None,
    now: datetime | None = None,
) -> float:
    """Sum ``cost_usd`` from spend-bearing spans on the UTC calendar day.

    Counts only ``DAILY_SPEND_KINDS`` (``run``, ``clone_turn``, ``critic``,
    ``eval``) so ``run_task`` costs recorded via ``write_run_log`` are included
    without double-counting ``subagent`` wraps of the same run.

    The day boundary is **UTC midnight** (not the local timezone). Raises
    ``DailySpendCorrupt`` when any JSONL line is unreadable or has a non-finite
    / negative ``cost_usd``, so daemon spend caps can fail closed.
    """
    key = day or utc_day(now=now)
    directory = traces_dir()
    total = 0.0
    paths = sorted(directory.glob("*.jsonl"))
    for path in paths:
        if path.name.startswith("."):
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except OSError as exc:
            raise DailySpendCorrupt(f"cannot read traces {path.name}: {exc}") from exc
        for line_no, line in enumerate(text.splitlines(), start=1):
            if not line.strip():
                continue
            try:
                data = json.loads(line)
            except json.JSONDecodeError as exc:
                raise DailySpendCorrupt(
                    f"corrupt trace line {path.name}:{line_no}: {exc}"
                ) from exc
            if not isinstance(data, dict):
                raise DailySpendCorrupt(
                    f"corrupt trace line {path.name}:{line_no}: expected object"
                )
            raw_cost = data.get("cost_usd", 0.0)
            if isinstance(raw_cost, bool) or not isinstance(raw_cost, (int, float)):
                raise DailySpendCorrupt(
                    f"corrupt trace line {path.name}:{line_no}: "
                    "cost_usd must be a finite non-negative number"
                )
            if not math.isfinite(raw_cost) or raw_cost < 0:
                raise DailySpendCorrupt(
                    f"corrupt trace line {path.name}:{line_no}: "
                    "cost_usd must be a finite non-negative number"
                )
            try:
                span = _span_from_dict(data)
            except (TypeError, ValueError) as exc:
                raise DailySpendCorrupt(
                    f"corrupt trace line {path.name}:{line_no}: {exc}"
                ) from exc
            if span.kind not in DAILY_SPEND_KINDS:
                continue
            if _span_on_utc_day(span, key):
                total = round(total + float(raw_cost), 6)
    return total


def _otlp_attr(key: str, value: Any) -> dict[str, Any] | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return {"key": key, "value": {"boolValue": value}}
    if isinstance(value, int) and not isinstance(value, bool):
        return {"key": key, "value": {"intValue": str(value)}}
    if isinstance(value, float):
        if not math.isfinite(value):
            return None
        return {"key": key, "value": {"doubleValue": value}}
    if isinstance(value, str):
        return {"key": key, "value": {"stringValue": value}}
    return {"key": key, "value": {"stringValue": str(value)}}


def _provider_for_span(span: Span) -> str | None:
    extra = span.extra if isinstance(span.extra, dict) else {}
    for key in ("gen_ai.provider.name", "provider", "engine"):
        raw = extra.get(key)
        if isinstance(raw, str) and raw.strip():
            name = raw.strip().lower()
            if name in {"claude", "anthropic"}:
                return "anthropic"
            if name in {"gemini", "google"}:
                return "gcp.gen_ai"
            if name in {"codex", "openai"}:
                return "openai"
            return name
    if span.kind in {"clone_turn", "tool"}:
        return "anthropic"
    return None


def _operation_for_span(span: Span) -> str:
    if span.kind == "tool":
        return "execute_tool"
    if span.kind in {"clone_turn", "critic", "eval", "subagent", "run"}:
        return "chat"
    return span.kind or "chat"


def _span_start_end_nanos(span: Span) -> tuple[str, str]:
    started = _parse_span_started(span.started) or datetime.now(tz=UTC)
    start_ns = int(started.timestamp() * 1_000_000_000)
    end_ns = start_ns + max(0, int(span.duration_ms or 0)) * 1_000_000
    return str(start_ns), str(end_ns)


def _hex_id(text: str, *, nbytes: int) -> str:
    """Deterministic hex id of fixed length from an arbitrary string."""
    digest = uuid.uuid5(uuid.NAMESPACE_URL, text).hex
    return (digest * ((nbytes * 2 // len(digest)) + 1))[: nbytes * 2]


def _safe_extra_attrs(extra: dict[str, Any]) -> list[dict[str, Any]]:
    attrs: list[dict[str, Any]] = []
    for key, value in extra.items():
        if not isinstance(key, str):
            continue
        lowered = key.lower()
        if lowered in _SECRET_EXTRA_KEYS or _SECRET_KEY_RE.search(lowered):
            continue
        if key.startswith("gen_ai."):
            # Prefer first-class GenAI attributes built below.
            continue
        if isinstance(value, (dict, list)):
            continue
        if isinstance(value, str):
            value = scrub(value)
        attr = _otlp_attr(f"delegata.extra.{key}", value)
        if attr is not None:
            attrs.append(attr)
    return attrs


def parse_since(since: datetime | date | str) -> datetime:
    """Parse a ``--since`` filter into a timezone-aware UTC datetime.

    Accepts ``datetime``, ``date``, an ISO-8601 string, or a digit string meaning
    "N days ago". Raises ``ValueError`` with a clear message on bad input.
    """
    if isinstance(since, datetime):
        return since if since.tzinfo else since.replace(tzinfo=UTC)
    if isinstance(since, date) and not isinstance(since, datetime):
        return datetime(since.year, since.month, since.day, tzinfo=UTC)
    raw = str(since).strip()
    if not raw:
        raise ValueError("empty --since value")
    if raw.isdigit():
        return datetime.now(tz=UTC) - timedelta(days=int(raw))
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(
            f"invalid --since {raw!r}; use ISO-8601 or N (days ago)"
        ) from exc
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def span_to_otlp(span: Span) -> dict[str, Any]:
    """Map one Delegata Span to an OTLP JSON span (GenAI semantic conventions)."""
    cache_write = max(0, int(span.cache_creation_input_tokens or 0))
    cache_read = max(0, int(span.cache_read_input_tokens or 0))
    uncached = max(0, int(span.tokens_input or 0))
    # OTel: gen_ai.usage.input_tokens SHOULD include cached tokens. Anthropic
    # reports input_tokens without cache write/read, so sum them for export.
    total_input = uncached + cache_write + cache_read
    output = max(0, int(span.tokens_output or 0))

    operation = _operation_for_span(span)
    is_tool = span.kind == "tool" or operation == "execute_tool"
    provider = _provider_for_span(span)
    model = None
    if isinstance(span.extra, dict):
        for key in ("gen_ai.request.model", "model", "model_id"):
            raw = span.extra.get(key)
            if isinstance(raw, str) and raw.strip():
                model = raw.strip()
                break

    if is_tool:
        tool_name = (span.name or "").strip()
        name = f"execute_tool {tool_name}".strip() if tool_name else "execute_tool"
        span_kind = 1  # SPAN_KIND_INTERNAL
    else:
        name = (
            f"{operation} {model}" if model else f"{operation} {span.name or span.kind}"
        )
        span_kind = 3  # SPAN_KIND_CLIENT
    start_ns, end_ns = _span_start_end_nanos(span)

    attributes: list[dict[str, Any]] = []
    base_attrs: list[tuple[str, Any]] = [
        ("gen_ai.operation.name", operation),
        ("gen_ai.provider.name", provider),
        ("gen_ai.conversation.id", span.session_id or None),
        ("delegata.span.kind", span.kind or None),
        ("delegata.span.name", span.name or None),
        ("delegata.cost_usd", span.cost_usd if span.cost_usd else None),
    ]
    if is_tool:
        tool_name = (span.name or "").strip() or None
        base_attrs.append(("gen_ai.tool.name", tool_name))
        # Do not emit gen_ai.usage.* on execute_tool — parent turn already has it.
    else:
        base_attrs.extend(
            (
                ("gen_ai.request.model", model),
                ("gen_ai.usage.input_tokens", total_input if total_input else None),
                ("gen_ai.usage.output_tokens", output if output else None),
                (
                    "gen_ai.usage.cache_creation.input_tokens",
                    cache_write if cache_write else None,
                ),
                (
                    "gen_ai.usage.cache_read.input_tokens",
                    cache_read if cache_read else None,
                ),
            )
        )
    for key, value in base_attrs:
        attr = _otlp_attr(key, value)
        if attr is not None:
            attributes.append(attr)

    if span.error_class:
        attr = _otlp_attr("error.type", span.error_class)
        if attr is not None:
            attributes.append(attr)

    detail = scrub(span.detail) if span.detail else ""
    if detail:
        # Truncate; never export raw credential-looking detail.
        attr = _otlp_attr("delegata.detail", detail[:500])
        if attr is not None:
            attributes.append(attr)

    attributes.extend(
        _safe_extra_attrs(span.extra if isinstance(span.extra, dict) else {})
    )

    status_code = 2 if span.status == "error" else 1  # OTLP: 1=OK, 2=ERROR
    status: dict[str, Any] = {"code": status_code}
    if span.status == "error" and (span.error_class or detail):
        status["message"] = scrub(span.error_class or detail)[:200]

    trace_id = _hex_id(span.session_id or span.span_id, nbytes=16)
    span_id = _hex_id(span.span_id or f"{span.session_id}:{span.name}", nbytes=8)
    parent_id = _hex_id(span.parent_id, nbytes=8) if span.parent_id else None

    payload: dict[str, Any] = {
        "traceId": trace_id,
        "spanId": span_id,
        "name": name.strip(),
        "kind": span_kind,
        "startTimeUnixNano": start_ns,
        "endTimeUnixNano": end_ns,
        "attributes": attributes,
        "status": status,
    }
    if parent_id:
        payload["parentSpanId"] = parent_id
    return payload


def export_otlp_json(
    spans: list[Span] | None = None,
    *,
    session_id: str | None = None,
    status: str | None = None,
    since: datetime | date | str | None = None,
    task_id: str | None = None,
) -> dict[str, Any]:
    """Build an OTLP JSON payload (``resourceSpans``) from Delegata spans.

    Pure stdlib JSON — no OpenTelemetry SDK or collector dependency.
    """
    if spans is None:
        spans = list_spans(session_id=session_id, status=status)
    elif session_id or status:
        spans = [
            s
            for s in spans
            if (not session_id or s.session_id == session_id)
            and (not status or s.status == status)
        ]

    since_dt: datetime | None = None
    if since is not None:
        since_dt = parse_since(since)

    filtered: list[Span] = []
    for span in spans:
        if since_dt is not None:
            started = _parse_span_started(span.started)
            if started is None or started < since_dt.astimezone(UTC):
                continue
        if task_id:
            extra = span.extra if isinstance(span.extra, dict) else {}
            hay = " ".join(
                str(x)
                for x in (
                    span.session_id,
                    span.name,
                    span.detail,
                    extra.get("task_id"),
                    extra.get("task"),
                )
                if x
            )
            if task_id not in hay:
                continue
        filtered.append(span)

    otlp_spans = [span_to_otlp(span) for span in filtered]
    return {
        "resourceSpans": [
            {
                "resource": {
                    "attributes": [
                        {
                            "key": "service.name",
                            "value": {"stringValue": "delegata"},
                        }
                    ]
                },
                "scopeSpans": [
                    {
                        "scope": {"name": "delegata.traces", "version": "1.0.0"},
                        "spans": otlp_spans,
                    }
                ],
            }
        ]
    }
