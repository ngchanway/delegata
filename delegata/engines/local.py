"""Tool-capable local execution backend (runtime: local).

Runs a real agent CLI (Cursor Agent, Claude Code, or a custom runner) as a
subprocess in the task's repo, under the sandbox policy. This is what makes
`runtime: local` actually execute work instead of returning advisory text.

Configure the runner with DELEGATA_LOCAL_RUNNER, e.g.:
    export DELEGATA_LOCAL_RUNNER="cursor-agent -p {prompt}"
    export DELEGATA_LOCAL_RUNNER="claude -p {prompt}"
The {prompt} placeholder is replaced with the task prompt; when omitted, the
prompt is appended as the final argument.

When ``sandbox.mode`` is ``os``, the runner is wrapped in ``sandbox-exec``
(macOS) or ``bwrap`` (Linux) with a scrubbed environment. Missing wrappers or
an invalid sandbox policy fail closed — the runner is never started unconfined.
"""

import asyncio
import os
import shlex
import shutil
import signal
import sys
import tempfile
import uuid
from pathlib import Path

from ..agents import resolve_cwd
from ..sandbox import (
    SandboxConfigError,
    SandboxUnavailableError,
    command_violates_sandbox,
    git_files_changed,
    git_is_dirty,
    load_sandbox_policy,
    scrubbed_environ,
    wrap_local_runner_command,
)
from ..types import AgentProfile, TaskFile
from .base import BaseEngine, EngineResult, make_error_result

DEFAULT_RUNNER = "cursor-agent -p {prompt}"


def _terminate_process_group(process: asyncio.subprocess.Process) -> None:
    """SIGKILL the subprocess session/process group, then the process itself.

    Local runners are started with ``start_new_session=True`` so the child is
    its own process-group leader (pgid == pid). Killing the group reaps nested
    children (for example ``sleep`` under a shell) that would otherwise become
    orphans when only the parent is killed.
    """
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


class LocalAgentEngine(BaseEngine):
    """Executes tasks by launching a tool-capable agent CLI in the task repo."""

    engine_name = "local"
    display_name = "Local"

    def __init__(
        self, runner_template: str | None = None, timeout: float | None = None
    ):
        self.runner_template = (
            runner_template or os.environ.get("DELEGATA_LOCAL_RUNNER") or DEFAULT_RUNNER
        )
        self.timeout = timeout

    def build_command(self, prompt: str) -> list[str]:
        argv = shlex.split(self.runner_template)
        if any("{prompt}" in arg for arg in argv):
            return [arg.replace("{prompt}", prompt) for arg in argv]
        return argv + [prompt]

    async def run(
        self,
        task: TaskFile,
        profile: AgentProfile,
        prompt: str,
    ) -> EngineResult:
        run_id = f"local-{uuid.uuid4().hex[:8]}"
        agent_id = f"local-agent-{profile.name}"
        model = "local-runner"

        def error(message: str) -> EngineResult:
            print(f"[Local] Error: {message}", file=sys.stderr)
            return make_error_result(
                error=message,
                run_id=run_id,
                agent_id=agent_id,
                model=model,
                engine=self.engine_name,
            )

        try:
            policy = load_sandbox_policy()
        except SandboxConfigError as e:
            return error(f"Sandbox policy error (fail closed): {e}")

        try:
            cwd = resolve_cwd(profile, task.frontmatter.repo)
        except ValueError as e:
            return error(str(e))

        if not Path(cwd).is_dir():
            return error(f"Working directory does not exist: {cwd}")

        # Sandbox gate on the runner command itself (defence in depth for os mode)
        argv = self.build_command(prompt)
        violation = command_violates_sandbox(argv, policy)
        if violation:
            return error(f"Sandbox violation: {violation}")

        if policy.require_clean_git and git_is_dirty(cwd):
            print(f"[Local] Warning: git tree at {cwd} is dirty", file=sys.stderr)

        timeout = self.timeout or policy.max_runtime_seconds
        sandbox_temp: str | None = None
        launch_argv = argv
        launch_env: dict[str, str] | None = None

        if policy.mode == "os":
            sandbox_temp = tempfile.mkdtemp(prefix="delegata-sandbox-")
            try:
                launch_argv = wrap_local_runner_command(
                    argv,
                    repo_dir=cwd,
                    temp_dir=sandbox_temp,
                    policy=policy,
                )
            except (SandboxUnavailableError, SandboxConfigError) as e:
                shutil.rmtree(sandbox_temp, ignore_errors=True)
                return error(str(e))
            launch_env = scrubbed_environ(temp_dir=sandbox_temp)

        print(f"[{self.display_name}] Starting agent...")
        print(f"  Runner: {argv[0]}")
        print(f"  CWD: {cwd}")
        print(f"  Run ID: {run_id}")
        if policy.mode == "os":
            print(f"  Sandbox: os (network={'on' if policy.allow_network else 'off'})")

        process: asyncio.subprocess.Process | None = None
        try:
            try:
                process = await asyncio.create_subprocess_exec(
                    *launch_argv,
                    cwd=cwd,
                    env=launch_env,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    start_new_session=True,
                )
            except FileNotFoundError:
                missing = launch_argv[0] if launch_argv else argv[0]
                if policy.mode == "os":
                    return error(
                        f"OS sandbox wrapper or runner not found ({missing!r}). "
                        "Refusing to run the local runner unconfined."
                    )
                return error(
                    f"Runner '{argv[0]}' not found on PATH. "
                    "Set DELEGATA_LOCAL_RUNNER to a tool-capable agent CLI."
                )

            try:
                stdout, stderr = await asyncio.wait_for(
                    process.communicate(), timeout=timeout
                )
            except TimeoutError:
                _terminate_process_group(process)
                await process.wait()
                return error(f"Local run exceeded max_runtime_seconds ({timeout}s)")
            except asyncio.CancelledError:
                _terminate_process_group(process)
                try:
                    await process.wait()
                except Exception:
                    pass
                raise
        finally:
            if sandbox_temp is not None:
                shutil.rmtree(sandbox_temp, ignore_errors=True)

        output = stdout.decode(errors="replace")
        stderr_text = stderr.decode(errors="replace")

        print(f"\n{'=' * 80}")
        print("AGENT OUTPUT:")
        print(f"{'=' * 80}\n")
        print(output)
        print(f"{'=' * 80}\n")

        files_changed = git_files_changed(cwd)

        if process.returncode != 0:
            message = f"Runner exited with code {process.returncode}." + (
                f"\nstderr:\n{stderr_text}" if stderr_text.strip() else ""
            )
            result = error(message)
            result["summary"] = output
            result["files_changed"] = files_changed
            return result

        print(f"[{self.display_name}] Completed successfully")
        if files_changed:
            print(f"  Files changed: {len(files_changed)}")

        return {
            "status": "completed",
            "summary": output,
            "error": None,
            "runId": run_id,
            "agentId": agent_id,
            "engine": self.engine_name,
            "tokens_input": 0,
            "tokens_output": 0,
            "tokens_total": 0,
            "cost_usd": 0.0,
            "model": model,
            "files_changed": files_changed,
        }
