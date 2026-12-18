"""Outcome-based golden-case grader (layer: outcome).

Runs a declared check command against fixtures materialised in a throwaway
temp directory (optionally a git repo / worktree). Always offline and $0 —
no model calls. Fail-closed: invalid specs, non-zero exits, and timeouts all
fail the case. Temp dirs and worktrees are cleaned up even on error/timeout.
Never modifies the caller's real working tree.
"""

from __future__ import annotations

import math
import os
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from .sandbox import (
    DEFAULT_DENIED_PATTERNS,
    SandboxConfigError,
    SandboxPolicy,
    command_violates_sandbox,
    load_sandbox_policy,
    scrubbed_environ,
)

DEFAULT_OUTCOME_TIMEOUT_SECONDS = 30.0
MAX_OUTCOME_TIMEOUT_SECONDS = 300.0
MAX_CAPTURE_BYTES = 1 * 1024 * 1024
CAPTURE_TRUNCATION_MARKER = "\n...[truncated]...\n"
OUTCOME_ERROR_INVALID = "outcome_invalid"
OUTCOME_ERROR_FAILED = "outcome_failed"
OUTCOME_ERROR_TIMEOUT = "outcome_timeout"

# Extra keys kept so ``sys.executable`` / venv imports keep working while API
# keys and other secrets stay dropped by scrubbed_environ.
_OUTCOME_ENV_EXTRA = frozenset(
    {
        "PYTHONPATH",
        "VIRTUAL_ENV",
        "UV_PROJECT",
        "UV_PYTHON",
        "UV_PROJECT_ENVIRONMENT",
        "PYTHONHOME",
        "PYTHONNOUSERSITE",
    }
)


class OutcomeSpecError(ValueError):
    """Outcome check specification is missing or malformed."""


def _terminate_process_group(process: subprocess.Popen[bytes]) -> None:
    """SIGKILL the subprocess session/process group, then the process itself."""
    pid = process.pid
    if pid is not None:
        try:
            os.killpg(pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError, OSError):
            pass
    try:
        process.kill()
    except ProcessLookupError:
        pass


def outcome_scrubbed_environ(
    *,
    temp_dir: Path | str,
    base: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Scrub secrets like the OS sandbox, but keep interpreter discovery vars."""
    source = base if base is not None else os.environ
    env = scrubbed_environ(temp_dir=temp_dir, base=source)
    for key in _OUTCOME_ENV_EXTRA:
        value = source.get(key)
        if value:
            env[key] = value
    # Prefer the caller's PATH so ``uv`` / venv binaries resolve.
    path = source.get("PATH")
    if path:
        env["PATH"] = path
    return env


def _require_mapping(value: object, label: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise OutcomeSpecError(f"{label} must be a mapping")
    return value


def _parse_command(raw: object) -> list[str]:
    if isinstance(raw, list):
        if not raw:
            raise OutcomeSpecError("outcome.check.command must be non-empty")
        if not all(isinstance(item, str) and item for item in raw):
            raise OutcomeSpecError(
                "outcome.check.command list entries must be non-empty strings"
            )
        return list(raw)
    if isinstance(raw, str):
        parts = shlex.split(raw)
        if not parts:
            raise OutcomeSpecError("outcome.check.command must be non-empty")
        return parts
    raise OutcomeSpecError("outcome.check.command must be a string or list of strings")


def _parse_timeout(raw: object) -> float:
    if raw is None:
        return DEFAULT_OUTCOME_TIMEOUT_SECONDS
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        raise OutcomeSpecError(
            "outcome.check.timeout_seconds must be a positive number"
        )
    if not math.isfinite(raw) or raw <= 0:
        raise OutcomeSpecError(
            "outcome.check.timeout_seconds must be a positive number"
        )
    timeout = float(raw)
    if timeout > MAX_OUTCOME_TIMEOUT_SECONDS:
        raise OutcomeSpecError(
            f"outcome.check.timeout_seconds must be <= {MAX_OUTCOME_TIMEOUT_SECONDS:g}s "
            f"(got {timeout:g})"
        )
    return timeout


def _outcome_command_policy() -> SandboxPolicy:
    """Sandbox policy for outcome checks: allow interpreters, keep denied patterns."""
    try:
        denied = list(load_sandbox_policy().denied_patterns)
    except SandboxConfigError:
        denied = list(DEFAULT_DENIED_PATTERNS)
    runners = {
        "python",
        "python3",
        "git",
        "bash",
        "sh",
        "true",
        "false",
        "uv",
        Path(sys.executable).name,
    }
    return SandboxPolicy(allowed_runners=sorted(runners), denied_patterns=denied)


def _decode_capped(data: bytes | None, *, limit: int = MAX_CAPTURE_BYTES) -> str:
    """Decode captured bytes, truncating past ``limit`` with a clear marker."""
    if not data:
        return ""
    truncated = len(data) > limit
    text = data[:limit].decode("utf-8", errors="replace")
    if truncated:
        text += CAPTURE_TRUNCATION_MARKER
    return text


def _drain_pipe_capped(stream: Any, *, limit: int = MAX_CAPTURE_BYTES) -> bytes:
    """Read a pipe up to ``limit`` bytes; discard the rest so the child can exit."""
    buf = bytearray()
    while True:
        chunk = stream.read(65536)
        if not chunk:
            break
        if len(buf) < limit:
            need = limit - len(buf)
            buf.extend(chunk[:need])
        # else: keep draining without retaining bytes
    return bytes(buf)


def _parse_expect_exit(raw: object) -> int:
    if raw is None:
        return 0
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise OutcomeSpecError("outcome.check.expect_exit_code must be an int")
    return raw


def _as_str_list(raw: object, label: str) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, str):
        return [raw]
    if isinstance(raw, list) and all(isinstance(item, str) for item in raw):
        return list(raw)
    raise OutcomeSpecError(f"{label} must be a string or list of strings")


def _safe_relpath(raw: object, *, label: str) -> str:
    if not isinstance(raw, str) or not raw.strip():
        raise OutcomeSpecError(f"{label} must be a non-empty relative path")
    path = Path(raw)
    if path.is_absolute() or ".." in path.parts:
        raise OutcomeSpecError(f"{label} must be a relative path without '..'")
    return raw


def validate_outcome_spec(
    outcome: object, *, source: str = "outcome"
) -> dict[str, Any]:
    """Validate and normalise an ``outcome:`` block. Raises OutcomeSpecError."""
    data = _require_mapping(outcome, source)
    files_raw = data.get("files") or {}
    if not isinstance(files_raw, dict):
        raise OutcomeSpecError(f"{source}.files must be a mapping of path → content")
    files: dict[str, str] = {}
    for key, value in files_raw.items():
        rel = _safe_relpath(key, label=f"{source}.files key")
        if not isinstance(value, str):
            raise OutcomeSpecError(f"{source}.files[{key!r}] content must be a string")
        files[rel] = value

    git_raw = data.get("git", False)
    if isinstance(git_raw, bool):
        git_cfg: dict[str, Any] = {
            "init": git_raw,
            "commit": git_raw,
            "worktree": False,
        }
    elif isinstance(git_raw, dict):
        worktree = bool(git_raw.get("worktree", False))
        git_cfg = {
            "init": bool(git_raw.get("init", True)),
            # A worktree needs a commit; force commit when worktree is requested.
            "commit": True if worktree else bool(git_raw.get("commit", True)),
            "worktree": worktree,
        }
    else:
        raise OutcomeSpecError(f"{source}.git must be a bool or mapping")

    check_raw = data.get("check")
    if check_raw is None:
        raise OutcomeSpecError(f"{source}.check is required")
    check = _require_mapping(check_raw, f"{source}.check")
    if "command" not in check:
        raise OutcomeSpecError(f"{source}.check.command is required")
    command = _parse_command(check["command"])
    timeout = _parse_timeout(check.get("timeout_seconds"))
    expect_exit = _parse_expect_exit(check.get("expect_exit_code"))
    stdout_contains = _as_str_list(
        check.get("expect_stdout_contains"), f"{source}.check.expect_stdout_contains"
    )
    stderr_contains = _as_str_list(
        check.get("expect_stderr_contains"), f"{source}.check.expect_stderr_contains"
    )
    stdout_equals = check.get("expect_stdout_equals")
    if stdout_equals is not None and not isinstance(stdout_equals, str):
        raise OutcomeSpecError(f"{source}.check.expect_stdout_equals must be a string")

    expect_files_raw = check.get("expect_files") or []
    if not isinstance(expect_files_raw, list):
        raise OutcomeSpecError(f"{source}.check.expect_files must be a list")
    expect_files: list[dict[str, Any]] = []
    for idx, item in enumerate(expect_files_raw):
        item_map = _require_mapping(item, f"{source}.check.expect_files[{idx}]")
        rel = _safe_relpath(
            item_map.get("path"), label=f"{source}.check.expect_files[{idx}].path"
        )
        entry: dict[str, Any] = {"path": rel}
        if "exists" in item_map:
            if not isinstance(item_map["exists"], bool):
                raise OutcomeSpecError(
                    f"{source}.check.expect_files[{idx}].exists must be a bool"
                )
            entry["exists"] = item_map["exists"]
        else:
            entry["exists"] = True
        for field in ("contains", "equals"):
            if field in item_map:
                if not isinstance(item_map[field], str):
                    raise OutcomeSpecError(
                        f"{source}.check.expect_files[{idx}].{field} must be a string"
                    )
                entry[field] = item_map[field]
        expect_files.append(entry)

    return {
        "files": files,
        "git": git_cfg,
        "check": {
            "command": command,
            "timeout_seconds": timeout,
            "expect_exit_code": expect_exit,
            "expect_stdout_contains": stdout_contains,
            "expect_stderr_contains": stderr_contains,
            "expect_stdout_equals": stdout_equals,
            "expect_files": expect_files,
        },
    }


def _materialize_files(root: Path, files: dict[str, str]) -> None:
    for rel, content in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")


def _run_git(args: list[str], *, cwd: Path, env: dict[str, str]) -> None:
    completed = subprocess.run(
        ["git", *args],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or "").strip()[:300]
        raise OutcomeSpecError(f"git {' '.join(args)} failed: {detail}")


def _setup_git(
    root: Path,
    git_cfg: dict[str, Any],
    *,
    env: dict[str, str],
) -> Path:
    """Init a throwaway git repo (and optional worktree) under ``root``.

    Returns the directory the check command should use as cwd. All git state
    lives under ``root`` — the real working tree is never touched.
    """
    repo = root / "repo"
    repo.mkdir(parents=True, exist_ok=True)
    # Move any already-materialised files into the repo dir.
    for child in list(root.iterdir()):
        if child.name == "repo":
            continue
        target = repo / child.name
        shutil.move(str(child), str(target))

    git_env = {
        **env,
        "GIT_AUTHOR_NAME": "Delegata Outcome",
        "GIT_AUTHOR_EMAIL": "outcome@delegata.invalid",
        "GIT_COMMITTER_NAME": "Delegata Outcome",
        "GIT_COMMITTER_EMAIL": "outcome@delegata.invalid",
    }
    if git_cfg.get("init"):
        _run_git(["init", "-b", "main"], cwd=repo, env=git_env)
        _run_git(["config", "user.name", "Delegata Outcome"], cwd=repo, env=git_env)
        _run_git(
            ["config", "user.email", "outcome@delegata.invalid"], cwd=repo, env=git_env
        )
        if git_cfg.get("commit"):
            _run_git(["add", "-A"], cwd=repo, env=git_env)
            # Allow empty commit so an empty fixture tree still works.
            _run_git(
                ["commit", "--allow-empty", "-m", "outcome fixture"],
                cwd=repo,
                env=git_env,
            )

    if git_cfg.get("worktree"):
        worktree = root / "worktree"
        _run_git(
            ["worktree", "add", "--detach", str(worktree), "HEAD"],
            cwd=repo,
            env=git_env,
        )
        return worktree
    return repo


def _assert_files(cwd: Path, expect_files: list[dict[str, Any]]) -> list[str]:
    failures: list[str] = []
    for entry in expect_files:
        path = cwd / entry["path"]
        should_exist = entry.get("exists", True)
        exists = path.exists()
        if should_exist and not exists:
            failures.append(f"expected file missing: {entry['path']}")
            continue
        if not should_exist and exists:
            failures.append(f"file should not exist: {entry['path']}")
            continue
        if not should_exist or not exists:
            continue
        if not path.is_file():
            failures.append(f"expected a file at {entry['path']}")
            continue
        text = path.read_text(encoding="utf-8")
        if "equals" in entry and text != entry["equals"]:
            failures.append(f"file {entry['path']} content mismatch")
        if "contains" in entry and entry["contains"] not in text:
            failures.append(
                f"file {entry['path']} missing expected content {entry['contains']!r}"
            )
    return failures


def _run_check(
    *,
    cwd: Path,
    command: list[str],
    timeout: float,
    env: dict[str, str],
) -> tuple[int | None, str, str, str | None]:
    """Run check; returns (exit_code|None, stdout, stderr, error_tag).

    ``error_tag`` is ``timeout`` / ``launch`` / ``sandbox`` on infrastructure
    failure, else None. Captured stdout/stderr are capped at 1 MiB each.
    """
    import threading

    argv = list(command)
    # Resolve bare ``python`` to the interpreter running the harness so venv
    # packages (delegata itself) stay importable under a scrubbed env.
    if argv and argv[0] in {"python", "python3"}:
        argv[0] = sys.executable

    violation = command_violates_sandbox(argv, _outcome_command_policy())
    if violation:
        return None, "", f"sandbox violation: {violation}", "sandbox"

    try:
        process = subprocess.Popen(
            argv,
            cwd=cwd,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )
    except OSError as exc:
        return None, "", str(exc), "launch"

    stdout_b = b""
    stderr_b = b""
    assert process.stdout is not None
    assert process.stderr is not None

    def _read_stdout() -> None:
        nonlocal stdout_b
        stdout_b = _drain_pipe_capped(process.stdout)

    def _read_stderr() -> None:
        nonlocal stderr_b
        stderr_b = _drain_pipe_capped(process.stderr)

    readers = [
        threading.Thread(target=_read_stdout, daemon=True),
        threading.Thread(target=_read_stderr, daemon=True),
    ]
    for thread in readers:
        thread.start()

    try:
        process.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        _terminate_process_group(process)
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass
        for thread in readers:
            thread.join(timeout=2)
        return None, _decode_capped(stdout_b), _decode_capped(stderr_b), "timeout"

    for thread in readers:
        thread.join(timeout=5)
    return (
        process.returncode,
        _decode_capped(stdout_b),
        _decode_capped(stderr_b),
        None,
    )


def _cleanup_root(root: Path | None) -> None:
    if root is None:
        return
    # Remove worktrees first so git does not leave locks behind.
    worktree = root / "worktree"
    repo = root / "repo"
    if worktree.exists() and repo.exists() and (repo / ".git").exists():
        try:
            subprocess.run(
                ["git", "worktree", "remove", "--force", str(worktree)],
                cwd=repo,
                capture_output=True,
                timeout=30,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            pass
    shutil.rmtree(root, ignore_errors=True)


def run_outcome_check(outcome: object) -> dict[str, Any]:
    """Execute a validated outcome check. Returns a result dict (never raises for check fail).

    On invalid specs, returns ``ok=False`` with ``error_class=outcome_invalid``.
    Always cleans up throwaway directories.
    """
    root: Path | None = None
    try:
        spec = validate_outcome_spec(outcome)
    except OutcomeSpecError as exc:
        return {
            "ok": False,
            "passed": False,
            "error_class": OUTCOME_ERROR_INVALID,
            "failures": [str(exc)],
            "feedback": str(exc),
            "exit_code": None,
            "stdout": "",
            "stderr": "",
        }

    try:
        root = Path(tempfile.mkdtemp(prefix="delegata-outcome-"))
        env = outcome_scrubbed_environ(temp_dir=root)
        _materialize_files(root, spec["files"])

        cwd = root
        git_cfg = spec["git"]
        if git_cfg.get("init") or git_cfg.get("worktree"):
            cwd = _setup_git(root, git_cfg, env=env)

        check = spec["check"]
        exit_code, stdout, stderr, launch_err = _run_check(
            cwd=cwd,
            command=check["command"],
            timeout=check["timeout_seconds"],
            env=env,
        )

        if launch_err == "timeout":
            msg = f"outcome check timed out after {check['timeout_seconds']:g}s"
            return {
                "ok": False,
                "passed": False,
                "error_class": OUTCOME_ERROR_TIMEOUT,
                "failures": [msg],
                "feedback": msg,
                "exit_code": None,
                "stdout": stdout,
                "stderr": stderr,
            }
        if launch_err in ("launch", "sandbox"):
            msg = (
                stderr
                if launch_err == "sandbox"
                else f"outcome check failed to start: {stderr or 'unknown error'}"
            )
            return {
                "ok": False,
                "passed": False,
                "error_class": OUTCOME_ERROR_INVALID,
                "failures": [msg],
                "feedback": msg,
                "exit_code": None,
                "stdout": stdout,
                "stderr": stderr,
            }

        failures: list[str] = []
        expected_exit = check["expect_exit_code"]
        if exit_code != expected_exit:
            failures.append(f"exit code {exit_code} != expected {expected_exit}")
        if check["expect_stdout_equals"] is not None:
            if stdout != check["expect_stdout_equals"]:
                failures.append("stdout did not equal expected value")
        for needle in check["expect_stdout_contains"]:
            if needle not in stdout:
                failures.append(f"stdout missing {needle!r}")
        for needle in check["expect_stderr_contains"]:
            if needle not in stderr:
                failures.append(f"stderr missing {needle!r}")
        failures.extend(_assert_files(cwd, check["expect_files"]))

        passed = not failures
        feedback = "; ".join(failures) if failures else "outcome check passed"
        return {
            "ok": passed,
            "passed": passed,
            "error_class": None if passed else OUTCOME_ERROR_FAILED,
            "failures": failures,
            "feedback": feedback,
            "exit_code": exit_code,
            "stdout": stdout,
            "stderr": stderr,
        }
    except OutcomeSpecError as exc:
        return {
            "ok": False,
            "passed": False,
            "error_class": OUTCOME_ERROR_INVALID,
            "failures": [str(exc)],
            "feedback": str(exc),
            "exit_code": None,
            "stdout": "",
            "stderr": "",
        }
    except Exception as exc:  # noqa: BLE001 — fail closed on unexpected errors
        msg = f"outcome check internal error: {type(exc).__name__}: {exc}"
        return {
            "ok": False,
            "passed": False,
            "error_class": OUTCOME_ERROR_INVALID,
            "failures": [msg],
            "feedback": msg,
            "exit_code": None,
            "stdout": "",
            "stderr": "",
        }
    finally:
        _cleanup_root(root)
