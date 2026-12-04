"""Sandbox policy for tool-capable local execution (policies/sandbox.yaml)."""

import re
import subprocess
from dataclasses import dataclass, field

import yaml

from .paths import PATHS

DEFAULT_ALLOWED_RUNNERS = ["cursor-agent", "claude", "codex", "cursor"]
DEFAULT_DENIED_PATTERNS = ["rm -rf", "force-push", r"push --force", r"curl.*\|.*sh"]


@dataclass
class SandboxPolicy:
    allowed_runners: list[str] = field(
        default_factory=lambda: list(DEFAULT_ALLOWED_RUNNERS)
    )
    allowed_commands: list[str] = field(default_factory=list)
    denied_patterns: list[str] = field(
        default_factory=lambda: list(DEFAULT_DENIED_PATTERNS)
    )
    max_runtime_seconds: int = 600
    require_clean_git: bool = False


def _merge_denied(file_denied: object) -> list[str]:
    """Built-in denied patterns always apply, so an overlay cannot drop them."""
    merged = list(DEFAULT_DENIED_PATTERNS)
    if isinstance(file_denied, list):
        for pattern in file_denied:
            if pattern not in merged:
                merged.append(str(pattern))
    return merged


def load_sandbox_policy() -> SandboxPolicy:
    """Load policies/sandbox.yaml, falling back to safe defaults."""
    path = PATHS.resolve_layered("policies", "sandbox.yaml")
    try:
        loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, yaml.YAMLError):
        return SandboxPolicy()
    if not isinstance(loaded, dict):
        return SandboxPolicy()
    return SandboxPolicy(
        allowed_runners=loaded.get("allowed_runners") or list(DEFAULT_ALLOWED_RUNNERS),
        allowed_commands=loaded.get("allowed_commands") or [],
        denied_patterns=_merge_denied(loaded.get("denied_patterns")),
        max_runtime_seconds=int(loaded.get("max_runtime_seconds") or 600),
        require_clean_git=bool(loaded.get("require_clean_git", False)),
    )


def text_matches_denied(text: str, policy: SandboxPolicy | None = None) -> str | None:
    """Return the first denied pattern found in text, or None."""
    policy = policy or load_sandbox_policy()
    for pattern in policy.denied_patterns:
        if re.search(pattern, text, re.IGNORECASE):
            return pattern
    return None


def command_violates_sandbox(
    argv: list[str], policy: SandboxPolicy | None = None
) -> str | None:
    """Check a local runner command against the sandbox. Returns a reason or None."""
    policy = policy or load_sandbox_policy()
    if not argv:
        return "Empty runner command"

    executable = argv[0].rsplit("/", 1)[-1]
    if executable not in policy.allowed_runners:
        return (
            f"Runner '{executable}' is not in sandbox allowed_runners "
            f"({', '.join(policy.allowed_runners)})"
        )

    command_str = " ".join(argv)
    denied = text_matches_denied(command_str, policy)
    if denied:
        return f"Runner command matches denied pattern: {denied}"
    return None


def git_is_dirty(repo: str) -> bool:
    try:
        out = subprocess.run(
            ["git", "status", "--porcelain"],
            cwd=repo,
            capture_output=True,
            text=True,
            timeout=30,
        )
        return out.returncode == 0 and bool(out.stdout.strip())
    except Exception:
        return False


def git_files_changed(repo: str) -> list[str]:
    """Files changed in the working tree (from git status), for run log summaries."""
    try:
        out = subprocess.run(
            ["git", "status", "--porcelain"],
            cwd=repo,
            capture_output=True,
            text=True,
            timeout=30,
        )
        if out.returncode != 0:
            return []
        files = []
        for line in out.stdout.splitlines():
            if len(line) > 3:
                files.append(line[3:].strip())
        return files
    except Exception:
        return []
