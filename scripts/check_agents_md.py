#!/usr/bin/env python3
"""Keep AGENTS.md honest: its commands, paths and pointers must match the repo.

Stdlib + PyYAML only (already a dependency). Runs in well under a second.
Exit code 1 on any failure.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
AGENTS = ROOT / "AGENTS.md"
CI = ROOT / ".github" / "workflows" / "ci.yml"
MAX_BYTES = 16 * 1024  # loaded into every agent session; keep it short
POINTERS = {
    "CLAUDE.md": "@AGENTS.md",
    ".github/copilot-instructions.md": "AGENTS.md",
}
# Legacy formats, or second copies that tools would load on top of AGENTS.md
# (Antigravity combines AGENTS.md, GEMINI.md and .agents/AGENTS.md).
LEGACY = [
    ".cursorrules",
    ".ai-instructions",
    "GEMINI.md",
    ".agents/AGENTS.md",
    ".agents/GEMINI.md",
]
# State directories live in $DELEGATA_HOME, not in the checkout.
RUNTIME_DIRS = {
    "inbox/",
    "work/",
    "runs/",
    "sessions/",
    "traces/",
    "drafts/",
    "memory/",
    "improvements/",
    "logs/",
}
SELF = "uv run python scripts/check_agents_md.py"
errors: list[str] = []


def fail(msg: str) -> None:
    errors.append(msg)


def section(text: str, title: str) -> str:
    match = re.search(rf"^## {re.escape(title)}\n(.*?)(?=^## |\Z)", text, re.S | re.M)
    return match.group(1) if match else ""


def block_commands(text: str) -> list[str]:
    match = re.search(
        r"<!-- agents-md:commands:start -->(.*?)<!-- agents-md:commands:end -->",
        text,
        re.S,
    )
    if not match:
        fail("AGENTS.md: commands block markers not found")
        return []
    return [
        ln.strip()
        for ln in match.group(1).splitlines()
        if ln.strip() and not ln.startswith("```")
    ]


def ci_commands() -> list[str]:
    data = yaml.safe_load(CI.read_text())
    cmds: list[str] = []
    for job in data.get("jobs", {}).values():
        for step in job.get("steps", []):
            for ln in str(step.get("run", "")).splitlines():
                ln = ln.strip()
                if ln.startswith(("uv run", "bash scripts/")):
                    cmds.append(ln)
    return cmds


def check_commands(text: str) -> None:
    doc, ci = block_commands(text), ci_commands()
    for cmd in doc:
        if cmd not in ci:
            fail(f"AGENTS.md command not run in CI: {cmd}")
    for cmd in ci:
        if cmd not in doc:
            fail(f"CI command missing from AGENTS.md commands block: {cmd}")
    if SELF not in ci:
        fail("CI does not run the AGENTS.md check itself")


def check_paths(text: str) -> None:
    skip = section(text, "Never commit")
    for tok in re.findall(r"`([^`\s]+)`", text.replace(skip, "")):
        tok = tok.rstrip(",.")
        if (
            not re.fullmatch(r"[\w.\-/]+", tok)
            or "/" not in tok
            and not tok.endswith((".md", ".py", ".yaml", ".toml"))
        ):
            continue
        if tok.startswith(("/", "~", "http")) or "..." in tok or tok in RUNTIME_DIRS:
            continue
        if not (ROOT / tok).exists():
            fail(f"AGENTS.md references a path that does not exist: {tok}")


def check_cli(text: str) -> None:
    from click import Group  # imported lazily: click is a runtime dependency

    sys.path.insert(0, str(ROOT))
    from delegata.cli.main import main  # noqa: E402

    assert isinstance(main, Group)
    for sub in sorted(set(re.findall(r"uv run delegata ([a-z][\w-]*)", text))):
        if sub not in main.commands:
            fail(f"AGENTS.md mentions unknown CLI command: delegata {sub}")


def check_pointers() -> None:
    for rel, needle in POINTERS.items():
        path = ROOT / rel
        if not path.exists():
            fail(f"missing pointer file: {rel}")
        elif needle not in path.read_text():
            fail(f"{rel} must point to AGENTS.md (expected '{needle}')")
    for rel in LEGACY:
        if (ROOT / rel).exists():
            fail(f"duplicate or legacy instruction file should not exist: {rel}")


def check_hygiene() -> None:
    """Generic leak checks on tracked text files.

    Extra patterns (for example client names) come from the DELEGATA_DENYLIST
    env var or CI secret so they are never committed.
    """
    pats = [r"/Users/[A-Za-z]", r"/home/(?!runner\b)[a-z][\w.-]+/"]
    pats += [
        p for p in os.environ.get("DELEGATA_DENYLIST", "").splitlines() if p.strip()
    ]
    rx = re.compile("|".join(pats), re.I)
    files = subprocess.run(
        ["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, text=True, check=False
    ).stdout.split("\0")
    for rel in filter(None, files):
        if (
            rel == "uv.lock"
            or rel.endswith((".pdf", ".docx", ".png", ".jpg"))
            or rel == "scripts/check_agents_md.py"
        ):
            continue
        try:
            if rx.search((ROOT / rel).read_text(errors="ignore")):
                # Never print the match.
                fail(f"hygiene: personal path or denylisted term in {rel}")
        except (IsADirectoryError, FileNotFoundError):
            pass


def main() -> int:
    if not AGENTS.exists():
        print("AGENTS.md not found", file=sys.stderr)
        return 1
    text = AGENTS.read_text()
    if len(text.encode()) > MAX_BYTES:
        fail(f"AGENTS.md is {len(text.encode())} bytes; budget is {MAX_BYTES}")
    check_commands(text)
    check_paths(text)
    check_cli(text)
    check_pointers()
    check_hygiene()
    for err in errors:
        print(f"[FAIL] {err}", file=sys.stderr)
    if not errors:
        print("AGENTS.md check passed.")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
