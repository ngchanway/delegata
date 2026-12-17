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
from dataclasses import dataclass
from typing import Any

from .agents import load_agent_profile
from .deps import build_task_index, dependencies_satisfied
from .engines.index import assess_task_complexity
from .eval import (
    CRITIC_UNAVAILABLE,
    EvalVerdict,
    apply_critic_outcome,
    claim_for_critic,
    evaluate_run,
    is_grading_claim_stale,
    make_critic_complete_fn,
    release_grading_if_held,
    reset_stale_grading_to_pending,
    resolve_critic_spec,
)
from .markdown import write_task_file
from .notify import (
    KIND_DAILY_SPEND_CAP,
    one_line,
    record_event,
    record_run_failed,
    scan_approvals,
)
from .paths import PATHS
from .policy import (
    DaemonSpendPolicy,
    critic_policy,
    daemon_spend_policy,
    layer_b_required,
    matches_auto_done,
    needs_approval_before_run,
)
from .run import RunResult, run_task
from .runlogs import latest_run_log
from .tasks import find_task_by_id, list_work_tasks
from .traces import DailySpendCorrupt, sum_daily_trace_spend_usd, utc_day
from .types import TaskFile

PID_FILE_NAME = ".daemon.pid"
MAX_LOG_BYTES = 1_048_576


@dataclass(frozen=True)
class DailySpendGate:
    """Result of checking ``max_daily_cost_usd`` before a daemon cycle."""

    allowed: bool
    reason: str = ""
    spent_usd: float = 0.0
    cap_usd: float | None = None
    day: str = ""


def check_daily_spend_cap(
    *,
    policy: DaemonSpendPolicy | None = None,
    day: str | None = None,
) -> DailySpendGate:
    """Fail-closed gate for ``policies/rules.yaml`` ``max_daily_cost_usd``.

    Day boundary is **UTC midnight** (see ``utc_day`` / ``docs/daemon.md``).
    Disabled when the cap is null/omitted. Invalid caps and unreadable/corrupt
    trace spend state block further daemon runs.
    """
    spend_policy = policy if policy is not None else daemon_spend_policy()
    key = day or utc_day()
    if spend_policy.invalid:
        detail = spend_policy.reason or "max_daily_cost_usd is invalid"
        reason = f"{detail}; daemon runs blocked (fail closed)"
        return DailySpendGate(
            allowed=False, reason=reason, spent_usd=0.0, cap_usd=None, day=key
        )
    cap = spend_policy.max_daily_cost_usd
    if cap is None:
        return DailySpendGate(allowed=True, day=key)
    try:
        spent = sum_daily_trace_spend_usd(day=key)
    except DailySpendCorrupt as exc:
        reason = f"daily spend state unreadable ({exc}); daemon runs blocked"
        return DailySpendGate(
            allowed=False, reason=reason, spent_usd=0.0, cap_usd=float(cap), day=key
        )
    if spent >= float(cap):
        reason = (
            f"max_daily_cost_usd reached "
            f"(${spent:.6f} >= ${float(cap):.2f} UTC day {key})"
        )
        return DailySpendGate(
            allowed=False,
            reason=reason,
            spent_usd=spent,
            cap_usd=float(cap),
            day=key,
        )
    return DailySpendGate(
        allowed=True,
        spent_usd=spent,
        cap_usd=float(cap),
        day=key,
    )


def _alert_daily_spend_cap(gate: DailySpendGate) -> None:
    """Record a durable alert when the daemon spend cap blocks a cycle."""
    if gate.allowed or not gate.reason:
        return
    record_event(
        kind=KIND_DAILY_SPEND_CAP,
        title="Daily spend cap",
        detail=gate.reason,
        dedup_key=f"{KIND_DAILY_SPEND_CAP}:{gate.day}:{gate.reason[:80]}",
    )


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


def _task_runtime(task: TaskFile) -> str | None:
    try:
        return load_agent_profile(task.frontmatter.agent).runtime
    except Exception:  # noqa: BLE001 — missing profile → treat runtime as unknown
        return None


def _mark_critic_unavailable(task: TaskFile, reason: str) -> None:
    """Best-effort: leave the task in review with critic_unavailable."""
    verdict = EvalVerdict(
        passed=False,
        feedback=reason[:500],
        failures=[reason[:500]],
        error_class=CRITIC_UNAVAILABLE,
        layer="critic",
        skipped_reason="daemon_error",
    )
    try:
        apply_critic_outcome(task, verdict)
    except Exception as exc:  # noqa: BLE001 — never crash the daemon loop
        print(
            f"[daemon] critic mark-unavailable failed for {task.frontmatter.id}: {exc}"
        )


async def apply_pending_critics(task_ids: list[str] | None = None) -> int:
    """Run Layer B for review tasks still waiting on a critic verdict.

    Returns the number of tasks whose critic outcome was applied. Failures and
    ``critic_unavailable`` leave the task in ``review`` (never auto-done).
    Skips fresh ``grading`` claims held by a live spawn; reclaims stale ones
    whose task-file mtime is older than ``max(2 * timeout_seconds, 120)``.
    """
    timeout_seconds = critic_policy().timeout_seconds
    targets = []
    wanted = set(task_ids) if task_ids is not None else None
    for task in list_work_tasks():
        if wanted is not None and task.frontmatter.id not in wanted:
            continue
        if task.frontmatter.status != "review":
            continue
        verdict = task.frontmatter.critic_verdict
        if verdict == "grading" and is_grading_claim_stale(
            task, timeout_seconds=timeout_seconds
        ):
            reset = reset_stale_grading_to_pending(
                task.frontmatter.id, timeout_seconds=timeout_seconds
            )
            if reset is None:
                continue
            task = reset
            verdict = task.frontmatter.critic_verdict
        if verdict != "pending":
            continue
        runtime = _task_runtime(task)
        complexity = assess_task_complexity(task)
        if not layer_b_required(
            task.frontmatter, complexity=complexity, runtime=runtime
        ):
            continue
        targets.append(task)

    if not targets:
        return 0

    complete_fn = None
    try:
        complete_fn = make_critic_complete_fn(resolve_critic_spec())
    except Exception:  # noqa: BLE001 — missing engine → unavailable per task
        complete_fn = None

    applied = 0
    for task in targets:
        claimed = None
        persisted = False
        try:
            claimed = claim_for_critic(task.frontmatter.id)
            if claimed is None:
                # Spawn is grading this task, or it is no longer pending.
                continue

            log = latest_run_log(claimed.frontmatter.id)
            summary = ""
            files_changed: list[str] = []
            if log and log.path.exists():
                import frontmatter

                from .markdown import _as_list
                from .runlogs import summary_from_run_log

                meta = frontmatter.load(log.path).metadata
                files_changed = _as_list(meta.get("files_changed"))
                summary = summary_from_run_log(log.path) or str(
                    meta.get("summary") or ""
                )

            # Pass the real (possibly empty) summary so Layer A can fail closed.
            try:
                verdict = await evaluate_run(
                    claimed,
                    {
                        "status": "completed",
                        "summary": summary,
                        "files_changed": files_changed,
                    },
                    complete_fn=complete_fn,
                    session_id=f"daemon-critic-{claimed.frontmatter.id}",
                    skip_critic=False,
                    enforce_daily_cap=True,
                    already_claimed=True,
                )
                apply_critic_outcome(claimed, verdict)
                persisted = True
                applied += 1
                print(
                    f"[daemon] critic → {claimed.frontmatter.id} "
                    f"({'pass' if verdict.passed else verdict.error_class or 'fail'})"
                )
            except BaseException as exc:
                # CancelledError must propagate after we release the claim.
                release_grading_if_held(
                    claimed.frontmatter.id,
                    reason=f"daemon critic interrupted: {type(exc).__name__}: {exc}",
                )
                if isinstance(exc, Exception):
                    print(f"[daemon] critic error for {task.frontmatter.id}: {exc}")
                    target = find_task_by_id(task.frontmatter.id) or claimed
                    _mark_critic_unavailable(target, f"daemon critic error: {exc}")
                    applied += 1
                    continue
                raise
        except Exception as exc:  # noqa: BLE001 — isolate claim/setup failures
            print(f"[daemon] critic error for {task.frontmatter.id}: {exc}")
            target = claimed or find_task_by_id(task.frontmatter.id) or task
            _mark_critic_unavailable(target, f"daemon critic error: {exc}")
            applied += 1
        finally:
            if claimed is not None and not persisted:
                release_grading_if_held(
                    claimed.frontmatter.id,
                    reason="daemon critic outcome not persisted",
                )
    return applied


def auto_done_sweep() -> int:
    """Transition qualifying review tasks to done per auto_done policy rules.

    Never auto-completes a task that still requires a Layer B critic pass, or
    whose critic failed / was unavailable / is still grading.
    """
    completed = 0
    for task in list_work_tasks():
        if task.frontmatter.status != "review":
            continue

        runtime = _task_runtime(task)
        complexity = assess_task_complexity(task)
        if not matches_auto_done(
            task.frontmatter, complexity=complexity, runtime=runtime
        ):
            continue

        if layer_b_required(task.frontmatter, complexity=complexity, runtime=runtime):
            if task.frontmatter.critic_verdict != "passed":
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
                spend_policy = daemon_spend_policy()
                spend_gate = check_daily_spend_cap(policy=spend_policy)
                batch: list[TaskFile] = []
                failed = 0
                if not spend_gate.allowed:
                    print(f"[daemon] spend cap: {spend_gate.reason}")
                    append_daemon_log(
                        f"{datetime.datetime.now().isoformat(timespec='seconds')} "
                        f"spend_cap blocked: {spend_gate.reason}"
                    )
                    _alert_daily_spend_cap(spend_gate)
                else:
                    candidates = runnable_queued_tasks(self.max_concurrent)
                    cap_enabled = spend_policy.max_daily_cost_usd is not None
                    if candidates and not cap_enabled:
                        batch = candidates
                        print(
                            f"[daemon] running {len(batch)} task(s): "
                            + ", ".join(t.frontmatter.id for t in batch)
                        )
                        results = await asyncio.gather(
                            *(run_task(t.frontmatter.id) for t in batch),
                            return_exceptions=True,
                        )
                        failed = count_failures(batch, list(results))
                        await apply_pending_critics([t.frontmatter.id for t in batch])
                    elif candidates:
                        # Cap enabled: one-by-one with a re-check before each
                        # start so a batch cannot blow past max_daily_cost_usd.
                        results_list: list[RunResult | BaseException] = []
                        for task in candidates:
                            gate = check_daily_spend_cap(policy=spend_policy)
                            if not gate.allowed:
                                print(f"[daemon] spend cap: {gate.reason}")
                                append_daemon_log(
                                    f"{datetime.datetime.now().isoformat(timespec='seconds')} "
                                    f"spend_cap blocked: {gate.reason}"
                                )
                                _alert_daily_spend_cap(gate)
                                break
                            print(f"[daemon] running 1 task: {task.frontmatter.id}")
                            try:
                                result = await run_task(task.frontmatter.id)
                            except BaseException as exc:  # noqa: BLE001
                                result = exc
                            batch.append(task)
                            results_list.append(result)
                        if batch:
                            failed = count_failures(batch, results_list)
                            await apply_pending_critics(
                                [t.frontmatter.id for t in batch]
                            )

                # Also grade any leftover pending critics (e.g. prior cycle).
                # Spend-cap blocks new runs only; critic grading may still settle.
                await apply_pending_critics()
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
