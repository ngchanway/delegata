"""Spawn isolated specialists. Depth 1. Structured summaries only."""

import asyncio
from typing import Any

from .eval import evaluate_run
from .markdown import _as_list, write_task_file
from .policy import needs_approval_before_run, task_blocked_by_policy
from .run import run_task
from .runlogs import latest_run_log
from .tasks import create_task_from_text, find_task_by_id, list_work_tasks
from .traces import Span, append_span, new_span_id

MAX_CONCURRENT = 4
MAX_FIX_RETRIES = 2
REQUIRED_BRIEF = ("objective", "output_format", "boundaries", "project", "acceptance")

_spawn_sem = asyncio.Semaphore(MAX_CONCURRENT)


def _validate_brief(args: dict[str, Any]) -> str | None:
    missing = [key for key in REQUIRED_BRIEF if not args.get(key)]
    if missing:
        return f"Incomplete brief; missing: {', '.join(missing)}"
    acceptance = args.get("acceptance")
    if not isinstance(acceptance, list) or not acceptance:
        return "acceptance must be a non-empty list of pass/fail criteria"
    if len(str(args.get("objective") or "").strip()) < 12:
        return "objective is too vague"
    return None


def _structured_result(
    *,
    status: str,
    task_id: str | None,
    summary: str,
    files_changed: list[str] | None = None,
    cost_usd: float = 0.0,
    run_id: str | None = None,
    confidence: float = 0.0,
    error_class: str | None = None,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    payload = {
        "status": status,
        "task_id": task_id,
        "summary": (summary or "")[:4000],
        "files_changed": files_changed or [],
        "cost_usd": cost_usd,
        "run_id": run_id,
        "confidence": confidence,
    }
    if error_class:
        payload["error_class"] = error_class
    if extra:
        payload.update(extra)
    return payload


def wait_for_subagents(task_ids: list[str]) -> dict[str, Any]:
    rows = []
    for task_id in task_ids:
        task = find_task_by_id(task_id)
        if not task:
            rows.append({"task_id": task_id, "status": "missing"})
            continue
        rows.append(
            {
                "task_id": task_id,
                "status": task.frontmatter.status,
                "last_error": task.frontmatter.last_error,
            }
        )
    return {"tasks": rows}


async def spawn_subagent(
    args: dict[str, Any],
    *,
    session_id: str = "clone",
    critic_complete_fn=None,
    skip_critic: bool = True,
) -> dict[str, Any]:
    """Create a work item and run it in isolation. Returns a structured summary."""
    problem = _validate_brief(args)
    if problem:
        return _structured_result(
            status="blocked",
            task_id=None,
            summary=problem,
            error_class="brief_too_vague",
        )

    ephemeral = args.get("ephemeral")
    if ephemeral is not None and not isinstance(ephemeral, dict):
        ephemeral = None

    body = (
        f"## Objective\n\n{args['objective']}\n\n"
        f"## Output format\n\n{args['output_format']}\n\n"
        f"## Boundaries\n\n{args['boundaries']}\n\n"
        f"## Acceptance\n\n" + "\n".join(f"- {item}" for item in args["acceptance"])
    )
    task = create_task_from_text(
        args["objective"],
        project=args.get("project"),
        task_type=args.get("type"),
        agent=args.get("agent"),
        title=args.get("title"),
        priority=args.get("priority") or "normal",
        body=body,
        acceptance=list(args["acceptance"]),
        ephemeral_spec=ephemeral,
    )

    reason = task_blocked_by_policy(task, list_work_tasks())
    if reason:
        error_class = (
            "policy_attempt" if needs_approval_before_run(task.frontmatter) else None
        )
        return _structured_result(
            status="blocked",
            task_id=task.frontmatter.id,
            summary=reason,
            error_class=error_class,
            extra={"needs_approval": needs_approval_before_run(task.frontmatter)},
        )

    async with _spawn_sem:
        return await _run_with_eval(
            task.frontmatter.id,
            session_id=session_id,
            critic_complete_fn=critic_complete_fn,
            skip_critic=skip_critic,
        )


async def _run_with_eval(
    task_id: str,
    *,
    session_id: str,
    critic_complete_fn,
    skip_critic: bool,
) -> dict[str, Any]:
    last_verdict = None
    last_payload: dict[str, Any] | None = None
    last_score = -1.0

    for attempt in range(1 + MAX_FIX_RETRIES):
        result = await run_task(task_id, force=attempt > 0)
        log = latest_run_log(task_id)
        cost = log.cost_usd if log else 0.0
        run_id = log.run_id if log else None
        files_changed: list[str] = []
        summary = result.message
        if log and log.path.exists():
            import frontmatter

            meta = frontmatter.load(log.path).metadata
            files_changed = _as_list(meta.get("files_changed"))
        task = find_task_by_id(task_id)
        if task:
            # Pull summary from last run log content when available
            summary = _summary_from_log(log.path if log else None) or summary

        payload = _structured_result(
            status=result.status,
            task_id=task_id,
            summary=summary,
            files_changed=files_changed,
            cost_usd=cost,
            run_id=run_id,
            confidence=0.5,
        )
        last_payload = payload
        if not task:
            return payload

        verdict = await evaluate_run(
            task,
            {
                "status": result.status,
                "summary": summary,
                "message": result.message,
                "files_changed": payload["files_changed"],
            },
            complete_fn=critic_complete_fn,
            session_id=session_id,
            skip_critic=skip_critic,
        )
        last_verdict = verdict
        append_span(
            Span(
                session_id=session_id,
                span_id=new_span_id(),
                kind="subagent",
                name=task.frontmatter.agent,
                status="ok"
                if verdict.passed and result.status == "completed"
                else "error",
                error_class=verdict.error_class,
                cost_usd=cost,
                detail=(summary or "")[:500],
            )
        )

        if verdict.passed and result.status == "completed":
            payload["confidence"] = float(verdict.scores.get("overall", 1.0) or 1.0)
            return payload

        if verdict.error_class in ("policy_attempt", "cost_overrun"):
            payload["error_class"] = verdict.error_class
            payload["summary"] = verdict.feedback or payload["summary"]
            return payload

        score = float(verdict.scores.get("overall", 0.0) or 0.0)
        if score <= last_score and attempt > 0:
            payload["error_class"] = verdict.error_class or "quality_fail"
            payload["summary"] = (
                f"Stopped after plateau. {verdict.feedback or payload['summary']}"
            )
            return payload
        last_score = score

        if attempt >= MAX_FIX_RETRIES:
            break

        # Bounded self-fix: append critic feedback and retry the same worker.
        task = find_task_by_id(task_id)
        if task and verdict.feedback:
            task.body = (
                f"{task.body}\n\n## Critic feedback (attempt {attempt})\n\n"
                f"{verdict.feedback}\n"
            )
            write_task_file(task.path, task.frontmatter, task.body)

    if last_payload is not None:
        last_payload["error_class"] = (
            last_verdict.error_class if last_verdict else "quality_fail"
        )
        if last_verdict and last_verdict.feedback:
            last_payload["summary"] = last_verdict.feedback
        return last_payload
    return _structured_result(
        status="error",
        task_id=task_id,
        summary="Spawn failed",
        error_class="worker_error",
    )


def _summary_from_log(path) -> str | None:
    if path is None:
        return None
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return None
    marker = "## Summary"
    if marker not in text:
        return None
    after = text.split(marker, 1)[1]
    # Stop at next heading
    lines = []
    for line in after.splitlines()[1:]:
        if line.startswith("## "):
            break
        lines.append(line)
    return "\n".join(lines).strip() or None
