"""Append-only audit trail for human approval and rejection decisions.

Records are metadata-only (no task bodies or secrets) and live under
``$DELEGATA_HOME/approvals.jsonl``. Aligns with AGENTSEC04-BP02: who decided,
when, through which channel, and which task fingerprint was confirmed.

This module stays a leaf relative to ``tasks`` / ``notify`` / ``telegram.redact``
so those layers can call it without import cycles.
"""

from __future__ import annotations

import getpass
import hashlib
import json
import os
import re
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from .paths import PATHS
from .types import TaskFile

Decision = Literal["approved", "rejected"]
Channel = Literal["cli", "telegram", "clone"]

AUDIT_FILENAME = "approvals.jsonl"
_FILE_MODE = 0o600
_REDACTED = "[redacted]"
_REASON_SCRUBBERS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://)[^\s/@]+@"), rf"\1{_REDACTED}@"),
    (
        re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]{8,}"),
        rf"\1 {_REDACTED}",
    ),
    (
        re.compile(
            r"(?i)\b(api[_-]?key|x-api-key|access[_-]?token|auth[_-]?token|token"
            r"|secret|password|passwd|authorization)\b(\s*[:=]\s*)[\"']?[^\s\"',;]+"
        ),
        rf"\1\2{_REDACTED}",
    ),
    (
        re.compile(
            r"\b(?:sk-[A-Za-z0-9_-]{8,}|AIza[0-9A-Za-z_-]{20,}|gh[pousr]_[A-Za-z0-9]{20,}"
            r"|github_pat_[A-Za-z0-9_]{20,}|xox[abprs]-[A-Za-z0-9-]{10,}|AKIA[0-9A-Z]{16}"
            r"|\d{6,}:[A-Za-z0-9_-]{30,}|eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"
            r"\.[A-Za-z0-9_-]{8,})"
        ),
        _REDACTED,
    ),
)


def as_channel(value: str) -> Channel:
    if value == "cli" or value == "telegram" or value == "clone":
        return value
    return "cli"


@dataclass(frozen=True)
class ApprovalDecision:
    """One approve or reject decision. Metadata only — never a task body."""

    decision: Decision
    actor: str
    timestamp: str
    channel: Channel
    task_id: str
    task_fingerprint: str
    reason: str | None = None

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        if data.get("reason") is None:
            data.pop("reason", None)
        return data


def audit_path() -> Path:
    return PATHS.home / AUDIT_FILENAME


def default_cli_actor() -> str:
    """OS user for CLI / clone decisions, with a safe fallback."""
    try:
        name = getpass.getuser()
    except Exception:  # noqa: BLE001 - any failure must not block the decision
        name = ""
    name = (name or "").strip()
    return name or "unknown"


def telegram_actor(user_id: int) -> str:
    return f"telegram:{user_id}"


def _stamp(moment: datetime | None = None) -> str:
    when = moment if moment is not None else datetime.now(tz=UTC)
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return when.astimezone(UTC).isoformat(timespec="seconds")


def task_fingerprint(task: TaskFile) -> str:
    """Canonical hash of the fields a Confirm / Approve must still match.

    Shared by CLI and Telegram so both record the same fingerprint for the
    same task snapshot. Compute before mutate — approve changes status/approval.
    """
    # telegram.risk only depends on policy/sandbox/types — safe from cycles.
    from .telegram.risk import is_high_risk

    frontmatter = task.frontmatter
    payload = "\n".join(
        [
            frontmatter.id,
            frontmatter.status,
            frontmatter.approval,
            frontmatter.type,
            frontmatter.title,
            frontmatter.priority,
            "1" if is_high_risk(task) else "0",
            task.body,
        ]
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _flagged_project(entry: object) -> bool:
    if not isinstance(entry, dict):
        return False
    if entry.get("confidential") is True or entry.get("redact") is True:
        return True
    visibility = str(entry.get("visibility") or "").lower()
    return visibility in {"private", "confidential"}


def _confidential(task: TaskFile) -> bool:
    """True when reason/detail must be omitted. Fails closed on any error.

    Mirrors ``telegram.redact.task_is_confidential`` without importing it, so
    this module does not cycle through ``tasks`` / ``redact``.
    """
    try:
        from .projects import load_project_registry
        from .telegram.config import load_settings

        settings = load_settings()
        names = {str(name).lower() for name in settings.confidential_projects if name}
        registry = load_project_registry()
        candidates = [
            (task.frontmatter.project or "").lower(),
            (task.frontmatter.org or "").lower(),
        ]
        for key in candidates:
            if not key:
                continue
            if key in names:
                return True
            entry = registry.get(key)
            if _flagged_project(entry):
                return True
            for name, candidate in registry.items():
                aliases = [
                    str(alias).lower()
                    for alias in (candidate or {}).get("aliases", []) or []
                ]
                if key == str(name).lower() or key in aliases:
                    if _flagged_project(candidate):
                        return True
        return False
    except Exception:  # noqa: BLE001 - unknown means treat as confidential
        return True


def _scrub_reason(text: str) -> str:
    cleaned = text
    for pattern, replacement in _REASON_SCRUBBERS:
        cleaned = pattern.sub(replacement, cleaned)
    return cleaned


def _safe_reason(reason: str | None, *, confidential: bool) -> str | None:
    if reason is None or confidential:
        return None
    cleaned = ""
    for line in reason.splitlines():
        stripped = line.strip()
        if stripped:
            cleaned = _scrub_reason(stripped)
            break
    if not cleaned:
        return None
    if len(cleaned) > 200:
        return cleaned[:199].rstrip() + "…"
    return cleaned


def _ensure_permissions(path: Path) -> None:
    """Restrict an existing or newly created audit file to owner read/write."""
    try:
        os.chmod(path, _FILE_MODE)
    except OSError:
        pass


def record_decision(
    *,
    decision: Decision,
    task: TaskFile,
    fingerprint: str,
    actor: str,
    channel: Channel,
    reason: str | None = None,
    moment: datetime | None = None,
) -> ApprovalDecision:
    """Append one decision to the audit log. Never writes task bodies."""
    entry = ApprovalDecision(
        decision=decision,
        actor=actor,
        timestamp=_stamp(moment),
        channel=channel,
        task_id=task.frontmatter.id,
        task_fingerprint=fingerprint,
        reason=_safe_reason(reason, confidential=_confidential(task)),
    )
    path = audit_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    created = not path.exists()
    line = json.dumps(entry.to_dict(), ensure_ascii=False, separators=(",", ":"))
    with path.open("a", encoding="utf-8") as handle:
        handle.write(line + "\n")
        handle.flush()
        try:
            os.fsync(handle.fileno())
        except OSError:
            pass
    if created or path.exists():
        _ensure_permissions(path)
    return entry


def _parse_entry(raw: dict[str, Any]) -> ApprovalDecision | None:
    decision = raw.get("decision")
    channel = raw.get("channel")
    actor = raw.get("actor")
    timestamp = raw.get("timestamp")
    task_id = raw.get("task_id")
    fingerprint = raw.get("task_fingerprint")
    if decision not in ("approved", "rejected"):
        return None
    if channel not in ("cli", "telegram", "clone"):
        return None
    if not isinstance(actor, str) or not actor:
        return None
    if not isinstance(timestamp, str) or not timestamp:
        return None
    if not isinstance(task_id, str) or not task_id:
        return None
    if not isinstance(fingerprint, str) or not fingerprint:
        return None
    reason = raw.get("reason")
    if reason is not None and not isinstance(reason, str):
        reason = None
    return ApprovalDecision(
        decision=decision,
        actor=actor,
        timestamp=timestamp,
        channel=channel,
        task_id=task_id,
        task_fingerprint=fingerprint,
        reason=reason,
    )


def list_decisions(
    *,
    limit: int | None = None,
    task_id: str | None = None,
) -> list[ApprovalDecision]:
    """Read decisions newest-first. Skips blank and malformed lines."""
    path = audit_path()
    if not path.is_file():
        return []
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return []
    entries: list[ApprovalDecision] = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        try:
            raw = json.loads(stripped)
        except json.JSONDecodeError:
            continue
        if not isinstance(raw, dict):
            continue
        entry = _parse_entry(raw)
        if entry is None:
            continue
        if task_id is not None and entry.task_id != task_id:
            continue
        entries.append(entry)
    entries.reverse()
    if limit is not None and limit >= 0:
        return entries[:limit]
    return entries


def format_decision_line(entry: ApprovalDecision) -> str:
    """Single-line human summary with no confidential payload."""
    reason = f" — {entry.reason}" if entry.reason else ""
    return (
        f"{entry.timestamp}  {entry.decision:8s}  {entry.task_id}  "
        f"{entry.channel}/{entry.actor}  fp={entry.task_fingerprint[:12]}…{reason}"
    )


def briefing_lines(limit: int = 5) -> list[str]:
    """Recent decisions for morning briefing. Metadata only."""
    recent = list_decisions(limit=limit)
    if not recent:
        return []
    lines = [f"Recent approvals ({len(recent)} shown):"]
    for entry in recent:
        verb = "approved" if entry.decision == "approved" else "rejected"
        lines.append(f"  • {entry.task_id} {verb} via {entry.channel} by {entry.actor}")
    return lines
