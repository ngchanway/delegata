#!/usr/bin/env python3
"""Format weekly capability eval results for $GITHUB_STEP_SUMMARY.

Includes week-over-week pass^1 / pass^k when a prior results JSON is provided.
Graceful on missing current/previous files (never crashes the workflow).
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


def _load_json(path: Path | None) -> dict[str, object] | None:
    if path is None or not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "current",
        type=Path,
        help="Path to capability-results.json from this run",
    )
    parser.add_argument(
        "--previous",
        type=Path,
        default=None,
        help="Optional prior-week capability-results.json",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Write markdown here (default: stdout)",
    )
    args = parser.parse_args(argv)

    # Lazy import so the script stays runnable from a broken checkout for --help.
    from delegata.eval import format_capability_step_summary

    previous_path = args.previous
    if previous_path is not None and str(previous_path).strip() == "":
        previous_path = None

    text = format_capability_step_summary(
        _load_json(args.current),
        previous=_load_json(previous_path),
    )
    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(text, encoding="utf-8")
    else:
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
