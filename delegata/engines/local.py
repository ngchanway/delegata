"""Tool-capable local execution backend (runtime: local).

Runs a real agent CLI (Cursor Agent, Claude Code, or a custom runner) as a
subprocess in the task's repo, under the sandbox policy. This is what makes
`runtime: local` actually execute work instead of returning advisory text.

Configure the runner with DELEGATA_LOCAL_RUNNER, e.g.:
    export DELEGATA_LOCAL_RUNNER="cursor-agent -p {prompt}"
    export DELEGATA_LOCAL_RUNNER="claude -p {prompt}"
The {prompt} placeholder is replaced with the task prompt; when omitted, the
prompt is appended as the final argument.
"""

import asyncio
import os
import shlex
import sys
import uuid
from pathlib import Path

from ..agents import resolve_cwd
from ..sandbox import (
    command_violates_sandbox,
    git_files_changed,
    git_is_dirty,
    load_sandbox_policy,
)
from ..types import AgentProfile, TaskFile
from .base import BaseEngine, EngineResult, make_error_result

DEFAULT_RUNNER = "cursor-agent -p {prompt}"


class LocalAgentEngine(BaseEngine):
    """Executes tasks by launching a tool-capable agent CLI in the task repo."""

    engine_name = "local"
    display_name = "Local"

    def __init__(self, runner_template: str | None = None, timeout: int | None = None):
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
        policy = load_sandbox_policy()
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
            cwd = resolve_cwd(profile, task.frontmatter.repo)
        except ValueError as e:
            return error(str(e))

        if not Path(cwd).is_dir():
            return error(f"Working directory does not exist: {cwd}")

        # Sandbox gate on the runner command itself
        argv = self.build_command(prompt)
        violation = command_violates_sandbox(argv, policy)
        if violation:
            return error(f"Sandbox violation: {violation}")

        if policy.require_clean_git and git_is_dirty(cwd):
            print(f"[Local] Warning: git tree at {cwd} is dirty", file=sys.stderr)

        timeout = self.timeout or policy.max_runtime_seconds

        print(f"[{self.display_name}] Starting agent...")
        print(f"  Runner: {argv[0]}")
        print(f"  CWD: {cwd}")
        print(f"  Run ID: {run_id}")

        try:
            process = await asyncio.create_subprocess_exec(
                *argv,
                cwd=cwd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
        except FileNotFoundError:
            return error(
                f"Runner '{argv[0]}' not found on PATH. "
                "Set DELEGATA_LOCAL_RUNNER to a tool-capable agent CLI."
            )

        try:
            stdout, stderr = await asyncio.wait_for(
                process.communicate(), timeout=timeout
            )
        except asyncio.TimeoutError:
            process.kill()
            await process.wait()
            return error(f"Local run exceeded max_runtime_seconds ({timeout}s)")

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
