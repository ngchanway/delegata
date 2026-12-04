from .types import TaskFile

# Statuses where last_error is operationally meaningful in `status` output.
# blocked: engine/API failure or reject; queued: pre-flight (e.g. missing key).
_STATUS_WITH_ERROR = frozenset({"blocked", "queued"})
_ERROR_DISPLAY_LEN = 60


def summarize_by_status(tasks: list[TaskFile]) -> dict[str, int]:
    by_status: dict[str, int] = {}
    for t in tasks:
        s = t.frontmatter.status
        by_status[s] = by_status.get(s, 0) + 1
    return by_status


def _short_last_error(status: str, last_error: str | None) -> str:
    """Return a short last_error for status rows; empty when not applicable."""
    if status not in _STATUS_WITH_ERROR or not last_error:
        return ""
    text = last_error.strip()
    if len(text) <= _ERROR_DISPLAY_LEN:
        return text
    return text[: _ERROR_DISPLAY_LEN - 1].rstrip() + "…"


def format_status_table(tasks: list[TaskFile]) -> str:
    if not tasks:
        return "No tasks in work/."

    cols = {
        "id": 36,
        "status": 10,
        "type": 10,
        "priority": 8,
        "agent": 18,
        "error": _ERROR_DISPLAY_LEN,
    }

    header = [
        "ID".ljust(cols["id"]),
        "STATUS".ljust(cols["status"]),
        "TYPE".ljust(cols["type"]),
        "PRI".ljust(cols["priority"]),
        "AGENT".ljust(cols["agent"]),
        "ERROR".ljust(cols["error"]),
        "TITLE",
    ]
    header_str = " ".join(header)
    lines = [header_str, "-" * (len(header_str) + 20)]

    for t in tasks:
        fm = t.frontmatter
        error = _short_last_error(fm.status, fm.last_error)
        row = [
            fm.id[: cols["id"]].ljust(cols["id"]),
            fm.status.ljust(cols["status"]),
            fm.type.ljust(cols["type"]),
            fm.priority.ljust(cols["priority"]),
            fm.agent.ljust(cols["agent"]),
            error.ljust(cols["error"]),
            fm.title[:50],
        ]
        lines.append(" ".join(row))

    counts = summarize_by_status(tasks)
    counts_str = ", ".join(f"{k}={v}" for k, v in counts.items())
    lines.append(f"\nCounts: {counts_str}")
    return "\n".join(lines)
