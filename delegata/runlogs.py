"""Query helpers for run logs in runs/."""

from dataclasses import dataclass
from pathlib import Path

import frontmatter

from .paths import PATHS


@dataclass
class RunLog:
    path: Path
    task_id: str
    run_id: str
    status: str
    created: str
    engine: str
    model: str
    runtime: str | None
    duration_ms: int | None
    tokens_input: int
    tokens_output: int
    tokens_total: int
    cost_usd: float


def _to_int(value: object) -> int:
    """``int(value or 0)`` for frontmatter values.

    python-frontmatter loads YAML with ``yaml.SafeLoader``, so values are plain
    YAML types: int, float, str, bool, None, date/datetime, list or dict (never
    custom objects with ``__int__``). Falsy values give 0; numbers (bool
    included) and numeric strings (and bytes) are converted; anything else
    raises ``TypeError``, as ``int()`` did for those types. A non-numeric string
    raises ``ValueError``, also as before.
    """
    if not value:
        return 0
    if isinstance(value, (int, float, str, bytes)):
        return int(value)
    raise TypeError(f"expected a number, got {type(value).__name__}")


def _to_float(value: object) -> float:
    """``float(value or 0.0)`` for frontmatter values.

    Same contract as ``_to_int`` (SafeLoader-only YAML types): falsy values give
    0.0; numbers, numeric strings and bytes are converted; anything else raises
    ``TypeError``, as ``float()`` did for those types.
    """
    if not value:
        return 0.0
    if isinstance(value, (int, float, str, bytes)):
        return float(value)
    raise TypeError(f"expected a number, got {type(value).__name__}")


def _parse_run_log(path: Path) -> RunLog | None:
    try:
        meta = frontmatter.load(path).metadata
    except Exception:
        return None
    runtime = meta.get("runtime")
    duration_ms = meta.get("duration_ms")
    return RunLog(
        path=path,
        task_id=str(meta.get("task_id", "")),
        run_id=str(meta.get("run_id", "")),
        status=str(meta.get("status", "unknown")),
        created=str(meta.get("created", "")),
        engine=str(meta.get("engine", "n/a")),
        model=str(meta.get("model", "n/a")),
        runtime=None if runtime is None else str(runtime),
        duration_ms=None if duration_ms is None else _to_int(duration_ms),
        tokens_input=_to_int(meta.get("tokens_input")),
        tokens_output=_to_int(meta.get("tokens_output")),
        tokens_total=_to_int(meta.get("tokens_total")),
        cost_usd=_to_float(meta.get("cost_usd")),
    )


def list_run_logs(
    task_id: str | None = None, status: str | None = None
) -> list[RunLog]:
    """List parsed run logs, newest first, optionally filtered."""
    if not PATHS.runs.exists():
        return []
    pattern = f"{task_id}-*.md" if task_id else "*.md"
    logs = []
    for path in sorted(PATHS.runs.glob(pattern), reverse=True):
        if path.name.startswith("."):
            continue
        log = _parse_run_log(path)
        if not log:
            continue
        if task_id and log.task_id != task_id:
            continue
        if status and log.status != status:
            continue
        logs.append(log)
    return logs


def latest_run_log(task_id: str) -> RunLog | None:
    logs = list_run_logs(task_id=task_id)
    return logs[0] if logs else None


def summary_from_run_log(path: Path | None) -> str | None:
    """Extract the ``## Summary`` section body from a run log, if present."""
    if path is None:
        return None
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return None
    marker = "## Summary"
    if marker not in text:
        return None
    after = text.split(marker, 1)[1]
    lines: list[str] = []
    for line in after.splitlines()[1:]:
        if line.startswith("## "):
            break
        lines.append(line)
    return "\n".join(lines).strip() or None
