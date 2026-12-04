"""Append-only log for the Telegram bot. Message bodies are never written."""

from __future__ import annotations

import datetime
from pathlib import Path

from ..paths import PATHS


def log_path() -> Path:
    return PATHS.logs / "telegram.log"


def log_event(message: str) -> None:
    """Record one operational line. Callers must not include message text."""
    path = log_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    stamp = datetime.datetime.now(tz=datetime.timezone.utc).isoformat()
    with path.open("a", encoding="utf-8") as handle:
        handle.write(f"{stamp} {message}\n")
