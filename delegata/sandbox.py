"""Sandbox policy for tool-capable local execution (policies/sandbox.yaml).

Two layers:

1. Always-on allowlist / denylist (`allowed_runners`, `denied_patterns`,
   ``max_runtime_seconds``) — enforced in both ``mode: none`` and ``mode: os``.
2. Optional OS-level confinement (``mode: os``) via ``sandbox-exec`` (macOS) or
   ``bwrap`` (Linux): write access limited to the task repo and a dedicated temp
   directory, network off by default, scrubbed environment.

Invalid or unreadable sandbox policy fails closed (raises ``SandboxConfigError``)
rather than falling back to unconfined execution. When ``mode: os`` is set and
the platform wrapper is missing, runs are blocked (``SandboxUnavailableError``).
"""

from __future__ import annotations

import os
import platform
import re
import shutil
import subprocess
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final, Literal

import yaml

from .paths import PATHS

DEFAULT_ALLOWED_RUNNERS = ["cursor-agent", "claude", "codex", "cursor"]
DEFAULT_DENIED_PATTERNS = ["rm -rf", "force-push", r"push --force", r"curl.*\|.*sh"]

SandboxMode = Literal["none", "os"]
SANDBOX_MODES: Final[frozenset[str]] = frozenset({"none", "os"})

# Env vars passed through (when present) into an OS-sandboxed runner. Everything
# else — including API keys, tokens, and Delegata credential vars — is dropped.
_SCRUB_ENV_ALLOWLIST: Final[frozenset[str]] = frozenset(
    {
        "PATH",
        "LANG",
        "LC_ALL",
        "LC_CTYPE",
        "LC_MESSAGES",
        "LC_TIME",
        "LC_NUMERIC",
        "LC_COLLATE",
        "LC_MONETARY",
        "TERM",
        "TZ",
        "USER",
        "LOGNAME",
        "SHELL",
    }
)

_MACOS_SANDBOX_EXEC = "/usr/bin/sandbox-exec"


class SandboxConfigError(Exception):
    """Sandbox policy is missing required shape, invalid, or unreadable."""


class SandboxUnavailableError(Exception):
    """OS sandbox mode is configured but the platform wrapper cannot be used."""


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
    mode: SandboxMode = "none"
    allow_network: bool = False


def _merge_denied(file_denied: object) -> list[str]:
    """Built-in denied patterns always apply, so an overlay cannot drop them."""
    merged = list(DEFAULT_DENIED_PATTERNS)
    if isinstance(file_denied, list):
        for pattern in file_denied:
            if pattern not in merged:
                merged.append(str(pattern))
    return merged


def _parse_mode(raw: object, *, key_present: bool) -> SandboxMode:
    """Parse ``mode``.

    Omitting the key defaults to ``none`` (backwards compatible). An explicit
    ``mode: null`` / empty value fails closed when the file exists.
    """
    if not key_present:
        return "none"
    if raw is None:
        raise SandboxConfigError(
            "sandbox.mode must be one of: none, os "
            "(got null; omit the key to default to none)"
        )
    if raw == "none":
        return "none"
    if raw == "os":
        return "os"
    allowed = ", ".join(sorted(SANDBOX_MODES))
    raise SandboxConfigError(f"sandbox.mode must be one of: {allowed} (got {raw!r})")


def _parse_allow_network(raw: object) -> bool:
    if raw is None:
        return False
    if isinstance(raw, bool):
        return raw
    raise SandboxConfigError(f"sandbox.allow_network must be a boolean (got {raw!r})")


def _parse_max_runtime(raw: object) -> int:
    if raw is None:
        return 600
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise SandboxConfigError(
            f"sandbox.max_runtime_seconds must be a positive integer (got {raw!r})"
        )
    if raw <= 0:
        raise SandboxConfigError(
            f"sandbox.max_runtime_seconds must be a positive integer (got {raw!r})"
        )
    return raw


def _policy_from_mapping(loaded: dict[str, object]) -> SandboxPolicy:
    allowed_runners = loaded.get("allowed_runners")
    if allowed_runners is not None and not isinstance(allowed_runners, list):
        raise SandboxConfigError("sandbox.allowed_runners must be a list")
    allowed_commands = loaded.get("allowed_commands")
    if allowed_commands is not None and not isinstance(allowed_commands, list):
        raise SandboxConfigError("sandbox.allowed_commands must be a list")
    denied = loaded.get("denied_patterns")
    if denied is not None and not isinstance(denied, list):
        raise SandboxConfigError("sandbox.denied_patterns must be a list")

    return SandboxPolicy(
        allowed_runners=(
            [str(x) for x in allowed_runners]
            if allowed_runners
            else list(DEFAULT_ALLOWED_RUNNERS)
        ),
        allowed_commands=(
            [str(x) for x in allowed_commands] if allowed_commands else []
        ),
        denied_patterns=_merge_denied(denied),
        max_runtime_seconds=_parse_max_runtime(loaded.get("max_runtime_seconds")),
        require_clean_git=bool(loaded.get("require_clean_git", False)),
        mode=_parse_mode(loaded.get("mode"), key_present="mode" in loaded),
        allow_network=_parse_allow_network(loaded.get("allow_network")),
    )


def load_sandbox_policy() -> SandboxPolicy:
    """Load policies/sandbox.yaml.

    A missing file yields safe defaults (``mode: none``). When the file exists,
    an empty/comment-only/null document, broken YAML, an unreadable file, a
    non-mapping document, an explicit ``mode: null``, or an unknown ``mode``
    raises ``SandboxConfigError`` so callers fail closed instead of running
    unconfined. Omitting the ``mode`` key in an otherwise valid mapping still
    defaults to ``none``.
    """
    path = PATHS.resolve_layered("policies", "sandbox.yaml")
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return SandboxPolicy()
    except OSError as e:
        raise SandboxConfigError(f"Unable to read sandbox policy at {path}: {e}") from e

    try:
        loaded = yaml.safe_load(text)
    except yaml.YAMLError as e:
        raise SandboxConfigError(
            f"Sandbox policy is not valid YAML ({path}): {e}"
        ) from e

    if loaded is None:
        raise SandboxConfigError(
            f"Sandbox policy is empty or null ({path}); "
            "refusing to default to mode: none when the file exists"
        )
    if not isinstance(loaded, dict):
        raise SandboxConfigError(f"Sandbox policy must be a YAML mapping ({path})")
    try:
        return _policy_from_mapping(loaded)
    except SandboxConfigError as e:
        raise SandboxConfigError(f"{e} ({path})") from e


def validate_sandbox_policy() -> list[str]:
    """Validate sandbox.yaml. Returns problems (empty if valid).

    A missing file is not an error: ``load_sandbox_policy`` applies safe
    defaults (``mode: none``). Empty/null documents, broken YAML, unreadable
    files, explicit ``mode: null``, and unknown ``mode`` values are errors
    (fail closed).
    """
    path = PATHS.resolve_layered("policies", "sandbox.yaml")
    if not path.exists():
        return []
    try:
        load_sandbox_policy()
    except SandboxConfigError as e:
        return [str(e)]
    return []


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


# --- OS-level sandbox ---------------------------------------------------------


def escape_seatbelt_string(value: str) -> str:
    """Escape a path/string for embedding in a Seatbelt SBPL double-quoted literal.

    Quotes, backslashes, and control characters cannot inject SBPL syntax.
    """
    parts: list[str] = ['"']
    for ch in value:
        code = ord(ch)
        if ch == "\\":
            parts.append("\\\\")
        elif ch == '"':
            parts.append('\\"')
        elif ch == "\n":
            parts.append("\\n")
        elif ch == "\r":
            parts.append("\\r")
        elif ch == "\t":
            parts.append("\\t")
        elif code < 0x20 or code == 0x7F:
            parts.append(f"\\x{code:02x}")
        else:
            parts.append(ch)
    parts.append('"')
    return "".join(parts)


def generate_seatbelt_profile(
    repo_dir: Path,
    temp_dir: Path,
    *,
    allow_network: bool = False,
) -> str:
    """Build a Seatbelt SBPL profile that allows writes only to repo + temp."""
    repo = escape_seatbelt_string(str(repo_dir.resolve()))
    temp = escape_seatbelt_string(str(temp_dir.resolve()))
    lines = [
        "(version 1)",
        "(allow default)",
        "(deny file-write*)",
        f"(allow file-write* (subpath {repo}) (subpath {temp}))",
        # CLIs commonly redirect to these device nodes; keep them writable.
        '(allow file-write* (literal "/dev/null") '
        '(literal "/dev/zero") (literal "/dev/tty"))',
    ]
    if not allow_network:
        lines.append("(deny network*)")
    return "\n".join(lines) + "\n"


def resolve_os_sandbox_wrapper() -> tuple[str, Path]:
    """Return ``(platform, wrapper_path)`` or raise ``SandboxUnavailableError``."""
    system = platform.system()
    if system == "Darwin":
        path = Path(_MACOS_SANDBOX_EXEC)
        if not path.is_file() or not os.access(path, os.X_OK):
            raise SandboxUnavailableError(
                "sandbox.mode is 'os' but /usr/bin/sandbox-exec is not available "
                "on this macOS host; refusing to run the local runner unconfined"
            )
        return "darwin", path
    if system == "Linux":
        found = shutil.which("bwrap")
        if not found:
            raise SandboxUnavailableError(
                "sandbox.mode is 'os' but bwrap (bubblewrap) is not on PATH; "
                "install bubblewrap or set mode: none — refusing to run "
                "the local runner unconfined"
            )
        return "linux", Path(found)
    raise SandboxUnavailableError(
        f"sandbox.mode is 'os' but OS-level sandboxing is not supported on "
        f"{system!r}; refusing to run the local runner unconfined"
    )


def os_sandbox_wrapper_info() -> dict[str, str | bool]:
    """Doctor-facing status for the platform OS sandbox wrapper."""
    system = platform.system()
    if system == "Darwin":
        path = Path(_MACOS_SANDBOX_EXEC)
        available = path.is_file() and os.access(path, os.X_OK)
        return {
            "platform": "darwin",
            "wrapper": "sandbox-exec",
            "path": str(path),
            "available": available,
            "detail": (
                f"sandbox-exec at {path}"
                if available
                else f"sandbox-exec missing at {path}"
            ),
        }
    if system == "Linux":
        found = shutil.which("bwrap")
        available = bool(found)
        return {
            "platform": "linux",
            "wrapper": "bwrap",
            "path": found or "",
            "available": available,
            "detail": (
                f"bwrap at {found}" if available else "bwrap (bubblewrap) not on PATH"
            ),
        }
    return {
        "platform": system.lower() or "unknown",
        "wrapper": "",
        "path": "",
        "available": False,
        "detail": f"OS sandbox not supported on {system!r}",
    }


def scrubbed_environ(
    *,
    temp_dir: Path | str,
    base: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Minimal environment for an OS-sandboxed runner (no inherited secrets)."""
    source = base if base is not None else os.environ
    temp = str(Path(temp_dir).resolve())
    env: dict[str, str] = {
        "HOME": temp,
        "TMPDIR": temp,
        "TMP": temp,
        "TEMP": temp,
    }
    for key in _SCRUB_ENV_ALLOWLIST:
        value = source.get(key)
        if value:
            env[key] = value
    if "PATH" not in env:
        env["PATH"] = "/usr/bin:/bin:/usr/sbin:/sbin"
    return env


def build_bwrap_command(
    argv: list[str],
    *,
    repo_dir: Path,
    temp_dir: Path,
    allow_network: bool = False,
    bwrap_path: str | Path = "bwrap",
) -> list[str]:
    """Construct a bubblewrap argv that confines writes to repo + temp."""
    repo = str(repo_dir.resolve())
    temp = str(temp_dir.resolve())
    cmd: list[str] = [
        str(bwrap_path),
        "--die-with-parent",
        "--new-session",
        "--unshare-pid",
        "--unshare-ipc",
        "--ro-bind",
        "/",
        "/",
        "--dev",
        "/dev",
        "--proc",
        "/proc",
        "--tmpfs",
        "/tmp",
        "--bind",
        repo,
        repo,
        "--bind",
        temp,
        temp,
        "--chdir",
        repo,
    ]
    if not allow_network:
        cmd.append("--unshare-net")
    # End of bwrap options — runner paths/flags must not be parsed as options.
    cmd.append("--")
    cmd.extend(argv)
    return cmd


def build_sandbox_exec_command(
    argv: list[str],
    *,
    repo_dir: Path,
    temp_dir: Path,
    allow_network: bool = False,
    sandbox_exec_path: str | Path = _MACOS_SANDBOX_EXEC,
) -> list[str]:
    """Construct a sandbox-exec argv with a generated Seatbelt profile."""
    profile = generate_seatbelt_profile(repo_dir, temp_dir, allow_network=allow_network)
    return [str(sandbox_exec_path), "-p", profile, *argv]


def wrap_local_runner_command(
    argv: list[str],
    *,
    repo_dir: Path | str,
    temp_dir: Path | str,
    policy: SandboxPolicy,
) -> list[str]:
    """Return ``argv`` unchanged for ``mode: none``, or an OS-wrapped command.

    Raises ``SandboxUnavailableError`` when ``mode: os`` cannot be satisfied.
    Never falls back to unconfined execution in that case.
    """
    if policy.mode == "none":
        return list(argv)

    if policy.mode != "os":
        # Defensive: load_sandbox_policy already rejects unknown modes.
        raise SandboxConfigError(
            f"sandbox.mode must be one of: {', '.join(sorted(SANDBOX_MODES))} "
            f"(got {policy.mode!r})"
        )

    if not argv:
        raise SandboxConfigError("Empty runner command")

    repo = Path(repo_dir).resolve()
    temp = Path(temp_dir).resolve()
    system, wrapper = resolve_os_sandbox_wrapper()
    if system == "darwin":
        return build_sandbox_exec_command(
            argv,
            repo_dir=repo,
            temp_dir=temp,
            allow_network=policy.allow_network,
            sandbox_exec_path=wrapper,
        )
    return build_bwrap_command(
        argv,
        repo_dir=repo,
        temp_dir=temp,
        allow_network=policy.allow_network,
        bwrap_path=wrapper,
    )


def bwrap_probe_usable() -> bool:
    """True when ``bwrap`` can run a trivial confined command (for tests)."""
    if platform.system() != "Linux" or not shutil.which("bwrap"):
        return False
    try:
        completed = subprocess.run(
            [
                "bwrap",
                "--die-with-parent",
                "--new-session",
                "--unshare-pid",
                "--unshare-ipc",
                "--ro-bind",
                "/",
                "/",
                "--dev",
                "/dev",
                "--proc",
                "/proc",
                "--tmpfs",
                "/tmp",
                "--unshare-net",
                "--",
                "true",
            ],
            capture_output=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return completed.returncode == 0
