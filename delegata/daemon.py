"""Scheduler daemon: unattended queue processing with policy gates (L3).

The daemon polls the work queue, runs tasks whose policy allows it (skipping
`approval: required` until approved), and sweeps review tasks that qualify for
auto-done. Ops tasks and local-runtime code tasks are never auto-completed.
"""

import asyncio
import datetime
import json
import os
import re
import signal
from typing import Any

from .agents import load_agent_profile
from .deps import build_task_index, dependencies_satisfied
from .engines.index import assess_task_complexity
from .markdown import write_task_file
from .notify import one_line, record_run_failed, scan_approvals
from .paths import PATHS
from .policy import matches_auto_done, needs_approval_before_run
from .run import RunResult, run_task
from .tasks import list_work_tasks
from .types import TaskFile

PID_FILE_NAME = ".daemon.pid"
MAX_LOG_BYTES = 1_048_576


def append_daemon_log(line: str) -> None:
    """Append one line to logs/daemon.log, keeping a single rotated file."""
    directory = PATHS.ensure("logs")
    path = directory / "daemon.log"
    if path.exists() and path.stat().st_size >= MAX_LOG_BYTES:
        rotated = directory / "daemon.log.1"
        if rotated.exists():
            rotated.unlink()
        path.replace(rotated)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(line.rstrip() + "\n")


def record_daemon_cycle(*, ran: int, auto_done: int, failed: int = 0) -> None:
    """Stamp the last cycle that finished. Doctor reads this file.

    ``ok`` is False when any run in the cycle failed.
    """
    directory = PATHS.ensure("logs")
    payload = {
        "last_cycle": datetime.datetime.now().isoformat(timespec="seconds"),
        "ran": ran,
        "auto_done": auto_done,
        "failed": failed,
        "ok": failed == 0,
    }
    (directory / "daemon-status.json").write_text(json.dumps(payload), encoding="utf-8")


def read_daemon_status() -> dict[str, Any] | None:
    path = PATHS.logs / "daemon-status.json"
    if not path.is_file():
        return None
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return loaded if isinstance(loaded, dict) else None


def count_failures(
    batch: list[TaskFile], results: list[RunResult | BaseException]
) -> int:
    """Failed runs in a cycle. An exception that escaped run_task also alerts.

    run_task records its own run_failed alerts; an exception it did not catch has
    not been recorded yet, so it is recorded here.
    """
    failed = 0
    for task, result in zip(batch, results, strict=True):
        if isinstance(result, BaseException):
            failed += 1
            record_run_failed(
                task,
                one_line(f"{type(result).__name__}: {result}"),
                setup=True,
            )
        elif result.status == "error":
            failed += 1
    return failed


def pid_file_path():
    return PATHS.work / PID_FILE_NAME


def parse_interval(text: str) -> float:
    """Parse '30s', '5m', '1h', or a plain number of seconds."""
    match = re.fullmatch(r"(\d+(?:\.\d+)?)([smh]?)", text.strip())
    if not match:
        raise ValueError(f"Invalid interval: {text!r} (use e.g. 30s, 5m, 1h)")
    value = float(match.group(1))
    unit = match.group(2)
    return value * {"": 1, "s": 1, "m": 60, "h": 3600}[unit]


def runnable_queued_tasks(limit: int) -> list[TaskFile]:
    """Queued tasks with satisfied dependencies that don't need approval."""
    tasks = list_work_tasks()
    index = build_task_index(tasks)
    runnable = [
        t
        for t in tasks
        if t.frontmatter.status == "queued"
        and not needs_approval_before_run(t.frontmatter)
        and dependencies_satisfied(t, index) is None
    ]
    priority_order = {"high": 0, "normal": 1, "low": 2}
    runnable.sort(
        key=lambda t: (priority_order.get(t.frontmatter.priority, 1), t.frontmatter.id)
    )
    return runnable[:limit]


def auto_done_sweep() -> int:
    """Transition qualifying review tasks to done per auto_done policy rules."""
    completed = 0
    for task in list_work_tasks():
        if task.frontmatter.status != "review":
            continue

        runtime = None
        try:
            runtime = load_agent_profile(task.frontmatter.agent).runtime
        except Exception:
            pass

        complexity = assess_task_complexity(task)
        if not matches_auto_done(
            task.frontmatter, complexity=complexity, runtime=runtime
        ):
            continue

        task.frontmatter.status = "done"
        stamp = datetime.datetime.now().isoformat(timespec="seconds")
        task.body = (
            f"{task.body}\n\n## Auto-done\n\n"
            f"Automatically completed by daemon at {stamp} per auto_done policy."
        )
        write_task_file(task.path, task.frontmatter, task.body)
        completed += 1
        print(f"[daemon] auto-done → {task.frontmatter.id}")
    return completed


class Daemon:
    def __init__(
        self,
        interval: float = 300.0,
        max_concurrent: int = 1,
        max_cycles: int | None = None,
    ):
        self.interval = interval
        self.max_concurrent = max(1, max_concurrent)
        self.max_cycles = max_cycles
        self._stop_event = asyncio.Event()

    def request_stop(self) -> None:
        self._stop_event.set()

    def _install_signal_handlers(self) -> None:
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            try:
                loop.add_signal_handler(sig, self.request_stop)
            except (NotImplementedError, RuntimeError):
                pass

    async def _sleep(self) -> None:
        try:
            await asyncio.wait_for(self._stop_event.wait(), timeout=self.interval)
        except TimeoutError:
            pass

    async def run(self) -> None:
        pid_path = pid_file_path()
        pid_path.parent.mkdir(parents=True, exist_ok=True)
        pid_path.write_text(str(os.getpid()))
        self._install_signal_handlers()

        print(
            f"[daemon] started (interval={self.interval:.0f}s, "
            f"max_concurrent={self.max_concurrent})"
        )

        cycles = 0
        try:
            while not self._stop_event.is_set():
                scan_approvals()
                batch = runnable_queued_tasks(self.max_concurrent)
                failed = 0
                if batch:
                    print(
                        f"[daemon] running {len(batch)} task(s): "
                        + ", ".join(t.frontmatter.id for t in batch)
                    )
                    results = await asyncio.gather(
                        *(run_task(t.frontmatter.id) for t in batch),
                        return_exceptions=True,
                    )
                    failed = count_failures(batch, list(results))

                completed = auto_done_sweep()
                ran = len(batch) if batch else 0
                record_daemon_cycle(ran=ran, auto_done=completed, failed=failed)
                stamp = datetime.datetime.now().isoformat(timespec="seconds")
                append_daemon_log(
                    f"{stamp} cycle ran={ran} auto_done={completed} failed={failed}"
                )

                cycles += 1
                if self.max_cycles is not None and cycles >= self.max_cycles:
                    break
                if not batch:
                    await self._sleep()
        finally:
            try:
                pid_path.unlink()
            except FileNotFoundError:
                pass
            print("[daemon] stopped")


def stop_daemon() -> int | None:
    """Signal a running daemon to stop. Returns its pid, or None when not running."""
    pid_path = pid_file_path()
    if not pid_path.exists():
        return None
    try:
        pid = int(pid_path.read_text().strip())
        os.kill(pid, signal.SIGTERM)
        return pid
    except (ValueError, ProcessLookupError):
        # Stale pid file
        pid_path.unlink()
        return None
