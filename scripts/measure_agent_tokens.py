#!/usr/bin/env python3
"""Measure token count for all agent files."""

from pathlib import Path
from typing import Any

# tiktoken is an optional, script-only dependency (not in pyproject), e.g. run with
# `uv run --with tiktoken python scripts/measure_agent_tokens.py`.
import tiktoken  # pyright: ignore[reportMissingImports]


def measure_agent(agent_path: Path) -> dict[str, Any]:
    """Measure token count for an agent file."""
    enc = tiktoken.encoding_for_model("gpt-4")
    content = agent_path.read_text()
    tokens = len(enc.encode(content))

    return {
        "agent": agent_path.stem,
        "tokens": tokens,
        "words": len(content.split()),
        "status": "✅" if tokens < 2000 else "⚠️  OVER BUDGET",
    }


def main():
    agents_dir = Path("agents")

    if not agents_dir.exists():
        print("Error: agents/ directory not found")
        return

    results: list[dict[str, Any]] = []
    for agent_file in agents_dir.glob("*.md"):
        # Skip template
        if agent_file.stem == "TEMPLATE":
            continue
        results.append(measure_agent(agent_file))

    if not results:
        print("No agent files found in agents/")
        return

    # Sort by token count (descending)
    results.sort(key=lambda x: x["tokens"], reverse=True)

    # Print table
    print(f"{'Agent':<35} {'Tokens':>8} {'Words':>8} {'Status'}")
    print("-" * 65)
    for r in results:
        print(f"{r['agent']:<35} {r['tokens']:>8} {r['words']:>8} {r['status']}")

    # Summary
    total = len(results)
    avg_tokens = sum(r["tokens"] for r in results) / total
    over_budget = sum(1 for r in results if r["tokens"] > 2000)

    print("\n" + "=" * 65)
    print(f"Total agents: {total}")
    print(f"Average tokens: {avg_tokens:.0f}")
    print(f"Over budget (>2000): {over_budget}")
    print(f"Budget compliance: {(total - over_budget) / total * 100:.1f}%")

    # Exit with error if any agents over budget
    if over_budget > 0:
        print(f"\n⚠️  {over_budget} agent(s) exceed token budget!")
        exit(1)


if __name__ == "__main__":
    main()
