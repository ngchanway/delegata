"""Clone tool schemas and handlers. Policy is enforced here, not in the prompt."""

import inspect
import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from .agents import list_available_agents, load_agent_profile
from .memory import append_memory, list_memory, read_memory
from .memory_index import (
    InvalidQueryError,
    MemoryIndexError,
)
from .memory_index import (
    search as search_memory_index,
)
from .policy import needs_approval_before_run, task_blocked_by_policy
from .skills import list_skills, load_skill
from .status import format_status_table, summarize_by_status
from .tasks import (
    approve_task,
    complete_task,
    create_task_from_text,
    find_task_by_id,
    list_work_tasks,
    reject_task,
)
from .traces import Span, append_span, new_span_id

AskUserFn = Callable[[str], str]


@dataclass
class ToolContext:
    session_id: str
    ask_user: AskUserFn
    allow_spawn: bool = True
    last_turn_span_id: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)


def _json(data: Any) -> str:
    return json.dumps(data, default=str, indent=2)


TOOLS: list[dict[str, Any]] = [
    {
        "name": "list_tasks",
        "description": "List work items, optionally filtered by status.",
        "input_schema": {
            "type": "object",
            "properties": {
                "status": {
                    "type": "string",
                    "description": "inbox|queued|running|review|done|blocked",
                }
            },
        },
    },
    {
        "name": "get_task",
        "description": "Get one task by id, including body.",
        "input_schema": {
            "type": "object",
            "properties": {"task_id": {"type": "string"}},
            "required": ["task_id"],
        },
    },
    {
        "name": "briefing",
        "description": "Queue, blockers, approvals, and recent cost summary.",
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "create_task",
        "description": (
            "Create a queued work item. Infers type, agent, approval, and repo. "
            "Optional [project] tag in text, or pass project explicitly."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "text": {"type": "string"},
                "project": {"type": "string"},
                "title": {"type": "string"},
                "priority": {"type": "string"},
                "agent": {"type": "string"},
                "type": {"type": "string"},
            },
            "required": ["text"],
        },
    },
    {
        "name": "run_task",
        "description": (
            "Run a queued task. Blocked if approval is required — call ask_user, "
            "then approve_task, then run_task again."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "task_id": {"type": "string"},
                "dry_run": {"type": "boolean"},
                "force": {"type": "boolean"},
            },
            "required": ["task_id"],
        },
    },
    {
        "name": "approve_task",
        "description": "Clear the approval gate (same as `delegata approve`).",
        "input_schema": {
            "type": "object",
            "properties": {"task_id": {"type": "string"}},
            "required": ["task_id"],
        },
    },
    {
        "name": "complete_task",
        "description": "Mark a task done after review.",
        "input_schema": {
            "type": "object",
            "properties": {
                "task_id": {"type": "string"},
                "note": {"type": "string"},
            },
            "required": ["task_id"],
        },
    },
    {
        "name": "list_agents",
        "description": "Agents the current user can access.",
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "load_skill",
        "description": "Load a skill playbook by name.",
        "input_schema": {
            "type": "object",
            "properties": {"name": {"type": "string"}},
            "required": ["name"],
        },
    },
    {
        "name": "read_memory",
        "description": "Read identity|preferences|people|decisions.",
        "input_schema": {
            "type": "object",
            "properties": {"name": {"type": "string"}},
            "required": ["name"],
        },
    },
    {
        "name": "append_memory",
        "description": "Append a note to a memory file.",
        "input_schema": {
            "type": "object",
            "properties": {
                "name": {"type": "string"},
                "text": {"type": "string"},
            },
            "required": ["name", "text"],
        },
    },
    {
        "name": "search_memory",
        "description": (
            "Read-only FTS5 search across local memory/, work/, runs/, and "
            "session summaries. Confidential content is excluded. Optional "
            "kind filter: memory|work|runs|sessions."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "limit": {"type": "integer"},
                "kind": {
                    "type": "string",
                    "description": "memory|work|runs|sessions",
                },
                "rebuild": {
                    "type": "boolean",
                    "description": "Rebuild the index before searching",
                },
            },
            "required": ["query"],
        },
    },
    {
        "name": "ask_user",
        "description": "Ask the human a question and wait for the reply. Use for approval and decisions.",
        "input_schema": {
            "type": "object",
            "properties": {"question": {"type": "string"}},
            "required": ["question"],
        },
    },
    {
        "name": "spawn_subagent",
        "description": (
            "Spawn an isolated specialist. Requires objective, output_format, "
            "boundaries, project, and acceptance (pass/fail criteria). "
            "Pass agent for a named profile, or ephemeral spec for a one-off."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "objective": {"type": "string"},
                "output_format": {"type": "string"},
                "boundaries": {"type": "string"},
                "project": {"type": "string"},
                "acceptance": {
                    "type": "array",
                    "items": {"type": "string"},
                },
                "agent": {"type": "string"},
                "title": {"type": "string"},
                "priority": {"type": "string"},
                "type": {"type": "string", "description": "code|knowledge|ops"},
                "ephemeral": {
                    "type": "object",
                    "description": "role, preamble, runtime, output_contract",
                },
            },
            "required": [
                "objective",
                "output_format",
                "boundaries",
                "project",
                "acceptance",
            ],
        },
    },
    {
        "name": "wait_for_subagents",
        "description": "Wait for previously spawned task ids (already awaited on spawn; use to poll).",
        "input_schema": {
            "type": "object",
            "properties": {"task_ids": {"type": "array", "items": {"type": "string"}}},
            "required": ["task_ids"],
        },
    },
    {
        "name": "label_turn",
        "description": "Record human feedback on the last turn (good/bad).",
        "input_schema": {
            "type": "object",
            "properties": {
                "verdict": {"type": "string", "description": "good or bad"},
                "reason": {"type": "string"},
            },
            "required": ["verdict"],
        },
    },
]


async def execute_tool(name: str, arguments: dict[str, Any], ctx: ToolContext) -> str:
    handler = _HANDLERS.get(name)
    if not handler:
        return _json({"error": f"Unknown tool: {name}"})
    try:
        result = handler(arguments or {}, ctx)
        if inspect.isawaitable(result):
            result = await result
        return result if isinstance(result, str) else _json(result)
    except (
        AttributeError,
        KeyError,
        OSError,
        RuntimeError,
        TypeError,
        ValueError,
    ) as exc:
        return _json({"error": str(exc)})


def _list_tasks(args: dict[str, Any], ctx: ToolContext) -> str:
    status = args.get("status")
    tasks = list_work_tasks()
    if status:
        tasks = [t for t in tasks if t.frontmatter.status == status]
    rows = [
        {
            "id": t.frontmatter.id,
            "title": t.frontmatter.title,
            "status": t.frontmatter.status,
            "type": t.frontmatter.type,
            "agent": t.frontmatter.agent,
            "approval": t.frontmatter.approval,
            "project": t.frontmatter.project,
        }
        for t in tasks
    ]
    return _json({"tasks": rows, "counts": summarize_by_status(list_work_tasks())})


def _get_task(args: dict[str, Any], ctx: ToolContext) -> str:
    task = find_task_by_id(args["task_id"])
    if not task:
        return _json({"error": f"Task not found: {args['task_id']}"})
    fm = task.frontmatter
    return _json(
        {
            "id": fm.id,
            "title": fm.title,
            "status": fm.status,
            "type": fm.type,
            "agent": fm.agent,
            "approval": fm.approval,
            "project": fm.project,
            "repo": fm.repo,
            "acceptance": fm.acceptance,
            "ephemeral_spec": fm.ephemeral_spec,
            "body": task.body,
        }
    )


def _briefing(args: dict[str, Any], ctx: ToolContext) -> str:
    from .runlogs import list_run_logs
    from .traces import list_spans, pass_rate, summarize_failures

    tasks = list_work_tasks()
    counts = summarize_by_status(tasks)
    needs_approval = [
        t.frontmatter.id
        for t in tasks
        if t.frontmatter.approval == "required" and t.frontmatter.status == "queued"
    ]
    blocked = [
        {"id": t.frontmatter.id, "error": t.frontmatter.last_error}
        for t in tasks
        if t.frontmatter.status == "blocked"
    ]
    logs = list_run_logs()
    cost = sum(log.cost_usd for log in logs)
    spans = list_spans()
    return _json(
        {
            "counts": counts,
            "need_approval": needs_approval,
            "blocked": blocked,
            "all_time_cost_usd": round(cost, 4),
            "pass_rate": pass_rate(spans),
            "failure_modes": summarize_failures(spans),
            "table": format_status_table(tasks),
        }
    )


def _create_task(args: dict[str, Any], ctx: ToolContext) -> str:
    task = create_task_from_text(
        args["text"],
        project=args.get("project"),
        task_type=args.get("type"),
        agent=args.get("agent"),
        priority=args.get("priority") or "normal",
        title=args.get("title"),
    )
    fm = task.frontmatter
    return _json(
        {
            "id": fm.id,
            "title": fm.title,
            "type": fm.type,
            "agent": fm.agent,
            "approval": fm.approval,
            "project": fm.project,
            "repo": fm.repo,
            "status": fm.status,
        }
    )


async def _run_task(args: dict[str, Any], ctx: ToolContext) -> str:
    from .run import run_task

    task = find_task_by_id(args["task_id"])
    if not task:
        return _json({"error": f"Task not found: {args['task_id']}"})
    reason = task_blocked_by_policy(task, list_work_tasks())
    if reason and not args.get("dry_run"):
        return _json(
            {
                "blocked": True,
                "reason": reason,
                "task_id": task.frontmatter.id,
                "needs_approval": needs_approval_before_run(task.frontmatter),
            }
        )
    result = await run_task(
        args["task_id"],
        dry_run=bool(args.get("dry_run")),
        force=bool(args.get("force")),
    )
    return _json(
        {
            "status": result.status,
            "task_id": result.task_id,
            "message": result.message,
            "log_path": str(result.log_path) if result.log_path else None,
        }
    )


def _approve_task(args: dict[str, Any], ctx: ToolContext) -> str:
    from .approvals import default_cli_actor

    task = approve_task(args["task_id"], actor=default_cli_actor(), channel="clone")
    if not task:
        return _json({"error": f"Task not found: {args['task_id']}"})
    return _json(
        {
            "id": task.frontmatter.id,
            "approval": task.frontmatter.approval,
            "status": task.frontmatter.status,
        }
    )


def _complete_task(args: dict[str, Any], ctx: ToolContext) -> str:
    task = complete_task(args["task_id"], args.get("note"))
    if not task:
        return _json({"error": f"Task not found: {args['task_id']}"})
    return _json({"id": task.frontmatter.id, "status": task.frontmatter.status})


def _list_agents(args: dict[str, Any], ctx: ToolContext) -> str:
    names = list_available_agents()
    rows = []
    for name in names:
        try:
            profile = load_agent_profile(name)
            rows.append(
                {
                    "name": name,
                    "runtime": profile.runtime,
                    "role": profile.role[:160],
                    "visibility": profile.visibility,
                }
            )
        except (OSError, TypeError, ValueError, KeyError):
            rows.append({"name": name})
    return _json({"agents": rows, "skills": list_skills(), "memory": list_memory()})


def _load_skill(args: dict[str, Any], ctx: ToolContext) -> str:
    skill = load_skill(args["name"])
    return _json(
        {
            "name": skill.name,
            "description": skill.description,
            "body": skill.body,
        }
    )


def _read_memory(args: dict[str, Any], ctx: ToolContext) -> str:
    return _json({"name": args["name"], "content": read_memory(args["name"])})


def _append_memory(args: dict[str, Any], ctx: ToolContext) -> str:
    path = append_memory(args["name"], args["text"])
    return _json({"ok": True, "path": path})


# Keep search_memory payloads small enough for clone context.
SEARCH_MEMORY_LIMIT_MAX = 50
SEARCH_MEMORY_TEXT_MAX = 240
_SEARCH_MEMORY_TRUNCATION = "…"


def _clip_search_text(text: str, *, max_len: int = SEARCH_MEMORY_TEXT_MAX) -> str:
    if len(text) <= max_len:
        return text
    if max_len <= len(_SEARCH_MEMORY_TRUNCATION):
        return _SEARCH_MEMORY_TRUNCATION[:max_len]
    return text[: max_len - len(_SEARCH_MEMORY_TRUNCATION)] + _SEARCH_MEMORY_TRUNCATION


def _search_memory(args: dict[str, Any], ctx: ToolContext) -> str:
    query = str(args.get("query") or "")
    limit_raw = args.get("limit", 20)
    try:
        limit = int(limit_raw)
    except (TypeError, ValueError):
        return _json(
            {"error": "limit must be an integer", "error_class": "invalid_args"}
        )
    if limit < 1:
        return _json(
            {"error": "limit must be >= 1", "error_class": "invalid_args", "hits": []}
        )
    capped = min(limit, SEARCH_MEMORY_LIMIT_MAX)
    kind = args.get("kind")
    rebuild = bool(args.get("rebuild") or False)
    try:
        hits = search_memory_index(
            query,
            limit=capped,
            kind=None if kind in (None, "") else str(kind),
            rebuild=rebuild,
        )
    except InvalidQueryError as exc:
        return _json({"error": str(exc), "error_class": "invalid_query", "hits": []})
    except MemoryIndexError as exc:
        return _json({"error": str(exc), "error_class": "memory_index", "hits": []})
    clipped = []
    for hit in hits:
        row = hit.to_dict()
        row["title"] = _clip_search_text(str(row.get("title") or ""))
        row["snippet"] = _clip_search_text(str(row.get("snippet") or ""))
        clipped.append(row)
    return _json(
        {
            "query": query,
            "limit": capped,
            "kind": kind,
            "hits": clipped,
            "truncated": limit > SEARCH_MEMORY_LIMIT_MAX,
        }
    )


def _ask_user(args: dict[str, Any], ctx: ToolContext) -> str:
    answer = ctx.ask_user(args["question"])
    return _json({"answer": answer})


async def _spawn_subagent(args: dict[str, Any], ctx: ToolContext) -> str:
    if not ctx.allow_spawn:
        return _json(
            {
                "error": "Subagents cannot spawn further subagents (depth 1).",
                "error_class": "policy_attempt",
            }
        )
    from .eval import make_critic_complete_fn, resolve_critic_spec
    from .subagents import spawn_subagent

    critic_fn = None
    try:
        critic_fn = make_critic_complete_fn(resolve_critic_spec())
    except Exception:  # noqa: BLE001 — spawn still runs; Layer B fails closed
        critic_fn = None

    return _json(
        await spawn_subagent(
            args,
            session_id=ctx.session_id,
            critic_complete_fn=critic_fn,
        )
    )


def _wait_for_subagents(args: dict[str, Any], ctx: ToolContext) -> str:
    from .subagents import wait_for_subagents

    return _json(wait_for_subagents(args.get("task_ids") or []))


def _label_turn(args: dict[str, Any], ctx: ToolContext) -> str:
    verdict = str(args.get("verdict") or "").lower()
    reason = args.get("reason") or ""
    error_class = None if verdict == "good" else "user_reject"
    append_span(
        Span(
            session_id=ctx.session_id,
            span_id=new_span_id(),
            parent_id=ctx.last_turn_span_id,
            kind="label",
            name=verdict or "label",
            status="ok" if verdict == "good" else "error",
            error_class=error_class,
            detail=reason,
        )
    )
    if verdict == "bad" and args.get("task_id"):
        from .approvals import default_cli_actor

        reject_task(
            args["task_id"],
            reason or "user rejected",
            actor=default_cli_actor(),
            channel="clone",
        )
    return _json({"ok": True, "verdict": verdict})


_HANDLERS: dict[str, Callable[[dict[str, Any], ToolContext], str | Awaitable[str]]] = {
    "list_tasks": _list_tasks,
    "get_task": _get_task,
    "briefing": _briefing,
    "create_task": _create_task,
    "run_task": _run_task,
    "approve_task": _approve_task,
    "complete_task": _complete_task,
    "list_agents": _list_agents,
    "load_skill": _load_skill,
    "read_memory": _read_memory,
    "append_memory": _append_memory,
    "search_memory": _search_memory,
    "ask_user": _ask_user,
    "spawn_subagent": _spawn_subagent,
    "wait_for_subagents": _wait_for_subagents,
    "label_turn": _label_turn,
}
