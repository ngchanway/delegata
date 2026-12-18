#!/usr/bin/env python3
"""Format weekly capability eval results for $GITHUB_STEP_SUMMARY.

Includes week-over-week pass^1 / pass^k when a prior results JSON is provided.
Graceful on missing current/previous files (never crashes the workflow).

Prefers ``delegata.eval.format_capability_step_summary`` when the package is
importable; otherwise falls back to a stdlib-only renderer so a failed
``uv sync`` still produces a readable summary.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path
from typing import Any


def _load_json(path: Path | None) -> dict[str, Any] | None:
    if path is None or not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def _finite_rate(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not math.isfinite(value):
        return None
    return float(value)


def _format_delta(value: float | None) -> str:
    if value is None:
        return "n/a"
    sign = "+" if value > 0 else ""
    return f"{sign}{value:.4f}"


def _stdlib_format_summary(
    current: dict[str, Any] | None,
    *,
    previous: dict[str, Any] | None = None,
) -> str:
    """Minimal markdown summary without importing delegata (CI fallback)."""
    lines: list[str] = ["# Capability eval results", ""]
    if not isinstance(current, dict):
        lines.append("No `capability-results.json` was written.")
        return "\n".join(lines) + "\n"

    pass_one = _finite_rate(current.get("pass^1"))
    if pass_one is None:
        pass_one = _finite_rate(current.get("pass_rate"))
    pass_k = _finite_rate(current.get("pass_all_k"))
    if pass_k is None:
        pass_k = _finite_rate(current.get("pass^k"))

    prev_one = None
    prev_k = None
    if isinstance(previous, dict):
        prev_one = _finite_rate(previous.get("pass^1"))
        if prev_one is None:
            prev_one = _finite_rate(previous.get("pass_rate"))
        prev_k = _finite_rate(previous.get("pass_all_k"))
        if prev_k is None:
            prev_k = _finite_rate(previous.get("pass^k"))

    lines.append(f"- **Status:** `{current.get('status', 'unknown')}`")
    lines.append(
        f"- **Engine / model:** `{current.get('engine')}` / `{current.get('model')}`"
    )
    lines.append(f"- **Trials (k):** `{current.get('trials')}`")
    lines.append(
        f"- **Spend:** `${current.get('cost_usd', 0):.6f}` / "
        f"`${current.get('max_cost_usd', 0):.2f}` "
        f"(budget_hit={current.get('budget_hit')})"
    )
    lines.append(
        f"- **Cases:** {current.get('ok', 0)}/{current.get('total', 0)} ok, "
        f"{current.get('failed', 0)} failed, {current.get('skipped', 0)} skipped "
        f"(pass^1={pass_one}, pass@k={current.get('pass_at_k')}, pass^k={pass_k})"
    )
    if prev_one is None and prev_k is None:
        lines.append(
            f"- **pass^1 / pass^k:** `{pass_one}` / `{pass_k}` (no prior week baseline)"
        )
    else:
        d1 = None if pass_one is None or prev_one is None else pass_one - prev_one
        dk = None if pass_k is None or prev_k is None else pass_k - prev_k
        lines.append(
            f"- **pass^1:** `{pass_one}` (Δ {_format_delta(d1)} vs prior week)"
        )
        lines.append(f"- **pass^k:** `{pass_k}` (Δ {_format_delta(dk)} vs prior week)")
    if current.get("error"):
        lines.append(f"- **Error:** {current['error']}")
    lines.append("")
    lines.append("| Case | layer | ok | pass_rate | pass@k | pass^k | trials |")
    lines.append("| --- | --- | --- | --- | --- | --- | --- |")
    for case in current.get("cases") or []:
        if not isinstance(case, dict):
            continue
        if case.get("skipped"):
            lines.append(
                f"| `{case.get('id')}` | {case.get('layer', '')} | skip | — | — | — | "
                f"{case.get('skip_reason', '')} |"
            )
            continue
        lines.append(
            f"| `{case.get('id')}` | {case.get('layer', '')} | {case.get('ok')} | "
            f"{case.get('pass_rate')} | {case.get('pass_at_k')} | "
            f"{case.get('pass_all_k')} | "
            f"{case.get('trials_completed')}/{current.get('trials')} |"
        )
    return "\n".join(lines) + "\n"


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

    previous_path = args.previous
    if previous_path is not None and str(previous_path).strip() == "":
        previous_path = None

    current = _load_json(args.current)
    previous = _load_json(previous_path)
    try:
        from delegata.eval import format_capability_step_summary

        text = format_capability_step_summary(current, previous=previous)
    except Exception:  # noqa: BLE001 — bare python3 / missing venv fallback
        text = _stdlib_format_summary(current, previous=previous)

    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(text, encoding="utf-8")
    else:
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
