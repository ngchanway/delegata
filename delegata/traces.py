"""Span-level traces for clone sessions, tools, subagents, and evals."""

import json
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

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
    cost_usd: float = 0.0
    error_class: str | None = None
    detail: str = ""
    extra: dict[str, Any] = field(default_factory=dict)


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
            extra = data.pop("extra", {}) or {}
            try:
                span = Span(**data, extra=extra)
            except TypeError:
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
