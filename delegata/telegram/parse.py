"""Command and plain-language parsing. No model calls."""

from __future__ import annotations

import re
from dataclasses import dataclass

_COMMANDS = {
    "start": "help",
    "help": "help",
    "new": "new",
    "add": "new",
    "tasks": "list",
    "status": "list",
    "list": "list",
    "queue": "list",
    "briefing": "briefing",
    "approve": "approve",
    "reject": "reject",
    "retry": "retry",
    "reopen": "retry",
    "task": "show",
    "show": "show",
}

# Task ids from slugify always contain a digit (the date prefix).
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_LIST = re.compile(
    r"^(?:status|tasks|list(?:\s+tasks)?|what'?s queued|queue|show tasks)\s*$",
    re.IGNORECASE,
)
_BRIEFING = re.compile(
    r"^(?:briefing|morning briefing|daily briefing)\s*$",
    re.IGNORECASE,
)
_HELP = re.compile(r"^(?:help|\?)\s*$", re.IGNORECASE)
_NEW_PREFIX = re.compile(
    r"^(?:new task|add task|todo|task|remind me to)\s*[:\-]?\s*(.*)$",
    re.IGNORECASE,
)
_APPROVE = re.compile(
    r"^(?:please\s+)?approve\s+(\S+)(?:\s+(confirm))?\s*$",
    re.IGNORECASE,
)
_REJECT = re.compile(
    r"^(?:please\s+)?reject\s+(\S+)(?:\s+(.*))?$",
    re.IGNORECASE,
)
_RETRY = re.compile(
    r"^(?:please\s+)?(?:retry|reopen)\s+(\S+)\s*$",
    re.IGNORECASE,
)
_SHOW = re.compile(
    r"^(?:show|task|status of)\s+(\S+)\s*$",
    re.IGNORECASE,
)


@dataclass
class Intent:
    kind: str
    text: str = ""
    task_id: str = ""
    reason: str = ""
    confirm: bool = False


def looks_like_task_id(value: str) -> bool:
    return bool(_ID.match(value) and re.search(r"\d", value) and len(value) >= 6)


def parse_intent(text: str) -> Intent:
    raw = (text or "").strip()
    if not raw:
        return Intent("unknown")
    if raw.startswith("/"):
        head, _, rest = raw[1:].partition(" ")
        head = head.split("@", 1)[0].lower()
        kind = _COMMANDS.get(head)
        if kind is None:
            return Intent("unknown")
        return _from_command(kind, rest.strip())
    return _from_plain(raw)


def _from_command(kind: str, rest: str) -> Intent:
    if kind in {"help", "list", "briefing"}:
        return Intent(kind)
    if kind == "new":
        return Intent("new", text=rest)
    if kind == "approve":
        return _approve_args(rest)
    if kind == "reject":
        return _reject_args(rest)
    if kind == "retry":
        return _retry_args(rest)
    if kind == "show":
        if looks_like_task_id(rest):
            return Intent("show", task_id=rest)
        if rest:
            return Intent("new", text=rest)
        return Intent("help")
    return Intent("unknown")


def _approve_args(rest: str) -> Intent:
    parts = rest.split()
    if not parts or not looks_like_task_id(parts[0]):
        return Intent("help")
    confirm = len(parts) == 2 and parts[1].lower() == "confirm"
    if len(parts) > 1 and not confirm:
        return Intent("help")
    return Intent("approve", task_id=parts[0], confirm=confirm)


def _reject_args(rest: str) -> Intent:
    parts = rest.split(maxsplit=1)
    if not parts or not looks_like_task_id(parts[0]):
        return Intent("help")
    reason = parts[1].strip() if len(parts) == 2 else ""
    return Intent("reject", task_id=parts[0], reason=reason)


def _retry_args(rest: str) -> Intent:
    parts = rest.split()
    if len(parts) != 1 or not looks_like_task_id(parts[0]):
        return Intent("help")
    return Intent("retry", task_id=parts[0])


def _from_plain(raw: str) -> Intent:
    if _HELP.match(raw):
        return Intent("help")
    if _LIST.match(raw):
        return Intent("list")
    if _BRIEFING.match(raw):
        return Intent("briefing")
    approve = _APPROVE.match(raw)
    if approve and looks_like_task_id(approve.group(1)):
        return Intent(
            "approve",
            task_id=approve.group(1),
            confirm=bool(approve.group(2)),
        )
    reject = _REJECT.match(raw)
    if reject and looks_like_task_id(reject.group(1)):
        return Intent(
            "reject",
            task_id=reject.group(1),
            reason=(reject.group(2) or "").strip(),
        )
    retry = _RETRY.match(raw)
    if retry and looks_like_task_id(retry.group(1)):
        return Intent("retry", task_id=retry.group(1))
    show = _SHOW.match(raw)
    if show and looks_like_task_id(show.group(1)):
        return Intent("show", task_id=show.group(1))
    prefixed = _NEW_PREFIX.match(raw)
    if prefixed and prefixed.group(1).strip():
        return Intent("new", text=prefixed.group(1).strip())
    if len(raw.split()) >= 3:
        return Intent("new", text=raw)
    return Intent("unknown")
