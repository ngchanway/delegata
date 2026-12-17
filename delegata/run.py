import datetime
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from .agents import (
    get_user_teams,
    profile_for_task,
    resolve_cwd,
    user_can_access_agent,
)
from .engines.base import BaseRetryEngine, EngineResult
from .engines.index import (
    assess_task_complexity,
    get_available_engines,
    get_engine,
    get_selection_summary,
    smart_select_engine_and_model,
)
from .engines.local import LocalAgentEngine
from .engines.models import ModelTier
from .engines.retry import is_retryable_by_message
from .locks import task_lock
from .markdown import write_task_file
from .notify import record_run_failed
from .paths import PATHS
from .policy import layer_b_required, status_after_success, task_blocked_by_policy
from .prompt import build_prompt, load_project_context
from .tasks import find_next_queued_task, find_task_by_id, list_work_tasks
from .traces import Span, append_span, new_span_id
from .types import AgentProfile, TaskFile


@dataclass
class RunContext:
    """Everything needed to execute (or dry-run) a task."""

    task: TaskFile
    profile: AgentProfile
    prompt: str
    selected_engine: str
    selected_model: str
    complexity: ModelTier
    cwd: str
    block_reason: str | None

    @property
    def backend_name(self) -> str:
        """Class name of the execution backend (shown in dry-run output)."""
        return type(resolve_backend(self)).__name__


def resolve_backend(ctx: "RunContext"):
    """Runtime dispatch: local profiles get the tool-capable backend."""
    if ctx.profile.runtime == "local":
        return LocalAgentEngine()
    return get_engine(ctx.selected_engine)


@dataclass
class RunResult:
    """Library-friendly outcome of a run; the CLI maps this to exit codes."""

    status: Literal["completed", "blocked", "error", "no_task"]
    task_id: str | None
    message: str
    log_path: Path | None = None


def _one_line_error(error: str | None, fallback: str = "Run failed") -> str:
    """First line of an error, truncated; never empty."""
    text = (error or fallback).strip() or fallback
    first = text.splitlines()[0].strip()
    if len(first) > 200:
        return first[:197] + "..."
    return first


def _preflight_engine(ctx: "RunContext"):
    """Resolve the backend and verify credentials before marking the task running.

    Raises ValueError with a setup hint when a required API key is missing.
    """
    engine = resolve_backend(ctx)
    if isinstance(engine, BaseRetryEngine):
        engine.resolve_api_key()
    return engine


def timestamp() -> str:
    return (
        datetime.datetime.now(tz=datetime.UTC)
        .isoformat()
        .replace(":", "-")
        .replace(".", "-")
    )


def write_run_log(
    task: TaskFile,
    data: EngineResult,
    runtime: str | None = None,
    duration_ms: int | None = None,
) -> Path:
    filename = f"{task.frontmatter.id}-{timestamp()}.md"
    log_path = PATHS.ensure("runs") / filename
    created = datetime.datetime.now(tz=datetime.UTC).isoformat()
    cost_usd = float(data.get("cost_usd") or 0.0)
    tokens_input = int(data.get("tokens_input") or 0)
    tokens_output = int(data.get("tokens_output") or 0)
    status = str(data.get("status") or "unknown")
    run_id = str(data.get("runId") or "n/a")
    engine = str(data.get("engine") or "n/a")
    model = str(data.get("model") or "n/a")

    error_section = ""
    error = data.get("error")
    if error:
        error_section = f"## Error\n\n```\n{error}\n```\n"

    metrics_section = ""
    if data.get("tokens_total"):
        metrics_section = f"""## Metrics

- **Model:** {model}
- **Tokens:** {tokens_input:,} input + {tokens_output:,} output = {data.get("tokens_total", 0):,} total
- **Cost:** ${cost_usd:.4f} USD

"""

    files_changed_section = ""
    files_changed = data.get("files_changed") or []
    if files_changed:
        files_list = "\n".join(f"- {f}" for f in files_changed)
        files_changed_section = f"## Files changed\n\n{files_list}\n"

    extra_frontmatter = ""
    if runtime:
        extra_frontmatter += f"runtime: {runtime}\n"
    if duration_ms is not None:
        extra_frontmatter += f"duration_ms: {duration_ms}\n"
    if files_changed:
        extra_frontmatter += "files_changed:\n" + "".join(
            f"  - {f}\n" for f in files_changed
        )

    content = f"""---
task_id: {task.frontmatter.id}
run_id: {run_id}
agent_id: {data.get("agentId", "n/a")}
engine: {engine}
status: {status}
created: {created}
tokens_input: {tokens_input}
tokens_output: {tokens_output}
tokens_total: {data.get("tokens_total", 0)}
cost_usd: {cost_usd}
model: {model}
{extra_frontmatter}---

# Run: {task.frontmatter.title}

{metrics_section}## Summary

{data.get("summary", "")}

{files_changed_section}{error_section}
"""
    log_path.write_text(content, encoding="utf-8")
    # Record spend into traces so daemon max_daily_cost_usd sees run_task costs.
    # Kind ``run`` is the authoritative task-run spend row; ``subagent`` spans that
    # wrap the same run keep cost for observability but are excluded from the sum.
    try:
        append_span(
            Span(
                session_id=f"run-{task.frontmatter.id}",
                span_id=new_span_id(),
                kind="run",
                name=task.frontmatter.id,
                status="ok" if status == "completed" else "error",
                started=created,
                duration_ms=int(duration_ms or 0),
                tokens_input=tokens_input,
                tokens_output=tokens_output,
                cost_usd=cost_usd,
                detail=(str(data.get("summary") or data.get("error") or ""))[:500],
                extra={
                    "task_id": task.frontmatter.id,
                    "run_id": run_id,
                    "engine": engine,
                    "model": model,
                },
            )
        )
    except OSError:
        # Never fail a run because the spend span could not be written; the run
        # log remains the source of truth on disk.
        pass
    return log_path


def prepare_run(
    task_id: str | None = None, force: bool = False
) -> RunContext | RunResult:
    """Resolve task, agent, prompt, and engine selection. Shared by run and dry-run."""
    task = find_task_by_id(task_id) if task_id else find_next_queued_task()
    if not task:
        return RunResult(
            status="no_task", task_id=task_id, message="No queued task found."
        )

    # Idempotent re-run guard: completed/reviewed tasks need an explicit --force
    if task.frontmatter.status in ("review", "done") and not force:
        return RunResult(
            status="blocked",
            task_id=task.frontmatter.id,
            message=(
                f"Task '{task.frontmatter.id}' is in status "
                f"'{task.frontmatter.status}'. Re-run with --force to execute again."
            ),
        )

    block_reason = task_blocked_by_policy(task, list_work_tasks())

    try:
        profile = profile_for_task(task)
    except FileNotFoundError:
        return RunResult(
            status="error",
            task_id=task.frontmatter.id,
            message=f"Agent profile not found: {task.frontmatter.agent}",
        )

    user_teams = get_user_teams()
    if not user_can_access_agent(profile, user_teams):
        teams_str = ", ".join(profile.teams) if profile.teams else "(unknown)"
        user_teams_str = ", ".join(user_teams) if user_teams else "(none)"
        hint = ""
        if profile.teams:
            hint = f'\nTo access this agent: export DELEGATA_USER_TEAMS="{profile.teams[0]}"'
        return RunResult(
            status="blocked",
            task_id=task.frontmatter.id,
            message=(
                f"Access denied: Agent '{profile.name}' requires team membership. "
                f"Agent teams: {teams_str}. Your teams: {user_teams_str}.{hint}"
            ),
        )

    project_context = load_project_context(task.frontmatter.project)
    prompt = build_prompt(profile, task, project_context)

    if profile.runtime == "local":
        try:
            cwd = resolve_cwd(profile, task.frontmatter.repo)
        except ValueError as e:
            cwd = "n/a"
            block_reason = block_reason or str(e)
    else:
        cwd = ", ".join(profile.repos) if profile.repos else "n/a"

    selected_engine, selected_model = smart_select_engine_and_model(
        task=task,
        preferred_engine=profile.engine,
        preferred_model=profile.model,
        runtime=profile.runtime,
    )
    complexity = assess_task_complexity(task)

    return RunContext(
        task=task,
        profile=profile,
        prompt=prompt,
        selected_engine=selected_engine,
        selected_model=selected_model,
        complexity=complexity,
        cwd=cwd,
        block_reason=block_reason,
    )


async def dry_run_task(task_id: str | None = None, force: bool = False) -> RunResult:
    ctx = prepare_run(task_id, force=force)
    if isinstance(ctx, RunResult):
        print(ctx.message)
        return ctx

    available = get_available_engines()
    selection_info = get_selection_summary(
        ctx.selected_engine, ctx.selected_model, ctx.complexity, available
    )

    print("Dry run — no agent invoked\n")
    print(f"  task:       {ctx.task.frontmatter.id}")
    print(f"  agent:      {ctx.profile.name} ({ctx.profile.runtime})")
    print(f"  backend:    {ctx.backend_name}")
    print(f"  complexity: {ctx.complexity}")
    print(
        f"  engine:     {ctx.selected_engine} (agent preference: {ctx.profile.engine})"
    )
    print(f"  model:      {ctx.selected_model} (agent preference: {ctx.profile.model})")
    print(f"  cwd:        {ctx.cwd}")
    print(f"  policy:     {ctx.block_reason or 'ok to run'}")
    print(f"  prompt:     {len(ctx.prompt)} chars")
    print(f"\n  {selection_info}")

    if ctx.block_reason:
        return RunResult(
            status="blocked", task_id=ctx.task.frontmatter.id, message=ctx.block_reason
        )
    return RunResult(
        status="completed", task_id=ctx.task.frontmatter.id, message="Dry run OK"
    )


async def run_task(
    task_id: str | None = None, dry_run: bool = False, force: bool = False
) -> RunResult:
    if dry_run:
        return await dry_run_task(task_id, force=force)

    ctx = prepare_run(task_id, force=force)
    if isinstance(ctx, RunResult):
        print(ctx.message)
        return ctx

    task = ctx.task
    if ctx.block_reason:
        message = f"Cannot run: {ctx.block_reason}"
        print(message)
        return RunResult(status="blocked", task_id=task.frontmatter.id, message=message)

    with task_lock(task.frontmatter.id) as acquired:
        if not acquired:
            message = f"Task '{task.frontmatter.id}' is already running (lock held)."
            print(message)
            return RunResult(
                status="blocked", task_id=task.frontmatter.id, message=message
            )
        return await _execute_run(ctx)


async def _execute_run(ctx: RunContext) -> RunResult:
    task = ctx.task
    all_tasks = list_work_tasks()

    # Override profile engine/model with smart selection (copy, don't mutate)
    from copy import copy

    runtime_profile = copy(ctx.profile)
    runtime_profile.engine = ctx.selected_engine
    runtime_profile.model = ctx.selected_model

    # Pre-flight before marking running: missing keys stay queued, no traceback.
    try:
        engine = _preflight_engine(ctx)
    except ValueError as exc:
        # Keep the full short setup hint (multi-line is intentional and safe).
        reason = str(exc).strip()
        print(reason, file=sys.stderr)
        task.frontmatter.status = "queued"
        task.frontmatter.last_error = _one_line_error(reason)
        write_task_file(task.path, task.frontmatter, task.body)
        record_run_failed(task, reason, setup=True)
        return RunResult(
            status="error",
            task_id=task.frontmatter.id,
            message=reason,
        )

    task.frontmatter.status = "running"
    write_task_file(task.path, task.frontmatter, task.body)

    print(f"Running task: {task.frontmatter.id}")
    print(f"  agent:      {ctx.profile.name} ({ctx.profile.runtime})")
    print(f"  backend:    {ctx.backend_name}")
    print(f"  complexity: {ctx.complexity}")
    print(f"  engine:     {ctx.selected_engine}")
    print(f"  model:      {ctx.selected_model}")

    started = datetime.datetime.now(tz=datetime.UTC)
    try:
        result = await engine.run(task, runtime_profile, ctx.prompt)

        # Orchestrator-level retry: one extra attempt on transient engine errors
        # (distinct from per-engine HTTP retries)
        status = result.get("status")
        error = result.get("error")
        if (
            status in ("error", "startup_error")
            and isinstance(error, str)
            and is_retryable_by_message(Exception(error))
        ):
            print("Transient engine error — retrying once at orchestrator level...")
            result = await engine.run(task, runtime_profile, ctx.prompt)
    except Exception as exc:  # noqa: BLE001 — never leave a task stuck in running
        reason = _one_line_error(str(exc))
        task.frontmatter.status = "blocked"
        task.frontmatter.last_error = reason
        task.frontmatter.last_run = datetime.datetime.now(tz=datetime.UTC).isoformat()
        write_task_file(task.path, task.frontmatter, task.body)
        print(f"\nRun failed: {reason}", file=sys.stderr)
        record_run_failed(task, reason)
        return RunResult(
            status="error",
            task_id=task.frontmatter.id,
            message=reason,
        )

    duration_ms = int(
        (datetime.datetime.now(tz=datetime.UTC) - started).total_seconds() * 1000
    )
    result.setdefault("engine", ctx.selected_engine)

    if result.get("status") in ("error", "startup_error"):
        task.frontmatter.status = "blocked"
        task.frontmatter.last_error = result.get("error") or "Run failed"
        task.frontmatter.last_run = datetime.datetime.now(tz=datetime.UTC).isoformat()
        write_task_file(task.path, task.frontmatter, task.body)

        # Propagate block to dependent tasks
        for dep_task in all_tasks:
            if task.frontmatter.id in dep_task.frontmatter.depends_on:
                dep_task.frontmatter.status = "blocked"
                dep_task.frontmatter.last_error = (
                    f"Dependency '{task.frontmatter.id}' failed"
                )
                write_task_file(dep_task.path, dep_task.frontmatter, dep_task.body)

        try:
            log_path = write_run_log(
                task, result, runtime=ctx.profile.runtime, duration_ms=duration_ms
            )
        except Exception:
            log_path = None

        reason = _one_line_error(result.get("error"))
        message = f"Run failed: {reason}. Log: {log_path or 'n/a'}"
        print(f"\n{message}")
        record_run_failed(task, reason)
        return RunResult(
            status="error",
            task_id=task.frontmatter.id,
            message=result.get("error") or message,
            log_path=log_path,
        )

    desired = status_after_success(task.frontmatter.approval, task.frontmatter.type)
    # Hold at review until Layer B passes when the critic is required for this
    # task (unreviewed/always). Never finalize as done before the critic runs.
    if layer_b_required(
        task.frontmatter,
        complexity=ctx.complexity,
        runtime=ctx.profile.runtime,
    ):
        task.frontmatter.status = "review"
        task.frontmatter.critic_verdict = "pending"
    else:
        task.frontmatter.status = desired
        task.frontmatter.critic_verdict = None
    task.frontmatter.last_run = datetime.datetime.now(tz=datetime.UTC).isoformat()
    task.frontmatter.last_error = None
    write_task_file(task.path, task.frontmatter, task.body)

    log_path = write_run_log(
        task, result, runtime=ctx.profile.runtime, duration_ms=duration_ms
    )

    # Approval-gated integration adapters (audit trail goes to the run log).
    # When Layer B is pending, defer dispatch until the critic passes
    # (see apply_critic_outcome); never draft before the critic approves.
    integration_error = None
    if task.frontmatter.integrations and task.frontmatter.critic_verdict != "pending":
        from .integrations import dispatch_integrations

        records = dispatch_integrations(task, result.get("summary", ""))
        with open(log_path, "a", encoding="utf-8") as f:
            f.write("\n## Integrations\n\n")
            for record in records:
                f.write(f"- {record.adapter}: {record.status} — {record.detail}\n")
                print(
                    f"  integration {record.adapter}: {record.status} ({record.detail})"
                )
        errors = [r for r in records if r.status == "error"]
        if errors:
            integration_error = (
                f"Integration '{errors[0].adapter}' failed: {errors[0].detail}"
            )
            task.frontmatter.status = "blocked"
            task.frontmatter.last_error = integration_error
            write_task_file(task.path, task.frontmatter, task.body)

    if integration_error:
        print(f"\n{integration_error}")
        record_run_failed(task, integration_error)
        return RunResult(
            status="error",
            task_id=task.frontmatter.id,
            message=integration_error,
            log_path=log_path,
        )

    print(f"\nDone → status: {task.frontmatter.status}")
    print(f"  log: {log_path}")
    return RunResult(
        status="completed",
        task_id=task.frontmatter.id,
        message=f"Done → status: {task.frontmatter.status}",
        log_path=log_path,
    )
