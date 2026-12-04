#!/usr/bin/env python3
"""Enforce per-module coverage gates (L1 readiness acceptance criteria).

Reads coverage.json (produced by `pytest --cov=delegata --cov-report=json`)
and fails when orchestrator modules drop below 80% or engine modules below 85%.
"""

import json
import sys
from pathlib import Path

ORCHESTRATOR_MODULES = [
    "delegata/tasks.py",
    "delegata/run.py",
    "delegata/policy.py",
    "delegata/agents.py",
    "delegata/markdown.py",
    "delegata/plan.py",
    "delegata/clone.py",
    "delegata/subagents.py",
    "delegata/eval.py",
    "delegata/traces.py",
]
ORCHESTRATOR_THRESHOLD = 80.0

ENGINE_PREFIX = "delegata/engines/"
ENGINE_THRESHOLD = 85.0


def main() -> int:
    coverage_file = Path("coverage.json")
    if not coverage_file.exists():
        print("coverage.json not found; run: pytest --cov=delegata --cov-report=json")
        return 2

    files = json.loads(coverage_file.read_text())["files"]
    failures = []

    def percent(path: str) -> float:
        summary = files[path]["summary"]
        return summary["percent_covered"]

    for module in ORCHESTRATOR_MODULES:
        if module not in files:
            failures.append(f"{module}: not measured")
            continue
        pct = percent(module)
        status = "OK " if pct >= ORCHESTRATOR_THRESHOLD else "FAIL"
        print(f"[{status}] {module}: {pct:.1f}% (gate {ORCHESTRATOR_THRESHOLD:.0f}%)")
        if pct < ORCHESTRATOR_THRESHOLD:
            failures.append(f"{module}: {pct:.1f}% < {ORCHESTRATOR_THRESHOLD:.0f}%")

    engine_files = [p for p in files if p.startswith(ENGINE_PREFIX)]
    for module in sorted(engine_files):
        pct = percent(module)
        status = "OK " if pct >= ENGINE_THRESHOLD else "FAIL"
        print(f"[{status}] {module}: {pct:.1f}% (gate {ENGINE_THRESHOLD:.0f}%)")
        if pct < ENGINE_THRESHOLD:
            failures.append(f"{module}: {pct:.1f}% < {ENGINE_THRESHOLD:.0f}%")

    if failures:
        print("\nCoverage gate failed:")
        for f in failures:
            print(f"  - {f}")
        return 1

    print("\nCoverage gates passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
