import datetime
from pathlib import Path
from typing import Any

import frontmatter

from .agents import default_agent_for_type, infer_agent_from_context
from .deps import build_task_index, dependencies_satisfied
from .markdown import (
    _as_approval,
    _as_opt_str,
    _as_priority,
    _as_str,
    local_date_str,
    read_task_file,
    slugify,
    write_task_file,
)
from .paths import PATHS
from .policy import infer_approval, infer_type_from_text
from .types import TaskFile, TaskFrontmatter, TaskType


def list_task_files(dir_path: Path) -> list[Path]:
    if not dir_path.exists():
        return []
    # Find markdown files, ignoring hidden ones
    paths = [
        p for p in dir_path.glob("*.md") if p.is_file() and not p.name.startswith(".")
    ]
    # Sort them alphabetically
    paths.sort()
    return paths


def list_work_tasks() -> list[TaskFile]:
    paths = list_task_files(PATHS.work)
    return [read_task_file(p) for p in paths]


def find_task_by_id(task_id: str) -> TaskFile | None:
    tasks = list_work_tasks()
    for t in tasks:
        if t.frontmatter.id == task_id:
            return t
    return None


def find_next_queued_task() -> TaskFile | None:
    tasks = list_work_tasks()
    index = build_task_index(tasks)
    runnable = [
        t
        for t in tasks
        if t.frontmatter.status == "queued" and dependencies_satisfied(t, index) is None
    ]
    priority_order = {"high": 0, "normal": 1, "low": 2}
    runnable.sort(
        key=lambda t: (priority_order.get(t.frontmatter.priority, 1), t.frontmatter.id)
    )
    return runnable[0] if runnable else None


def capture_to_inbox(text: str) -> str:
    import re

    from .projects import resolve_project_tag

    text = text.strip()

    # Extract [project] or [org] tag from text and resolve via the registry
    project = None
    org = None
    tag_match = re.search(r"\[([a-z0-9-]+)\]\s*", text, re.IGNORECASE)
    if tag_match:
        tag = tag_match.group(1).lower()
        # Remove tag from text
        text = re.sub(
            r"\[([a-z0-9-]+)\]\s*", "", text, count=1, flags=re.IGNORECASE
        ).strip()

        project = resolve_project_tag(tag)
        if project:
            org = project  # Same for now

    id_val = slugify(text[:60])
    # Keep capture ids unique if the same title lands twice the same local day.
    PATHS.ensure("inbox")
    path = PATHS.inbox / f"{id_val}.md"
    if path.exists():
        suffix = 2
        while True:
            candidate = f"{id_val}-{suffix}"
            candidate_path = PATHS.inbox / f"{candidate}.md"
            if not candidate_path.exists():
                id_val = candidate
                path = candidate_path
                break
            suffix += 1
    now = datetime.datetime.now().isoformat(timespec="seconds")
    lines = text.split("\n")
    title = lines[0][:80] if lines else "Untitled capture"

    body = f"## Capture\n\n{text}\n\n---\nCaptured: {now}\n"

    metadata: dict[str, object] = {
        "id": id_val,
        "title": title,
        "status": "inbox",
        "captured": local_date_str(),
    }

    # Add project/org if detected
    if project:
        metadata["project"] = project
    if org:
        metadata["org"] = org

    post = frontmatter.Post(body, handler=None, **metadata)
    path.write_text(frontmatter.dumps(post), encoding="utf-8")
    return str(path)


def triage_inbox() -> int:
    inbox_paths = list_task_files(PATHS.inbox)
    moved = 0

    for inbox_path in inbox_paths:
        post = frontmatter.load(inbox_path)
        body = post.content.strip()

        # Determine title
        lines = [line.strip() for line in body.splitlines() if line.strip()]
        title = lines[0][:80] if lines else "Untitled"
        meta_title = post.metadata.get("title")
        if isinstance(meta_title, str) and meta_title:
            title = meta_title[:80]

        id_val = _as_str(post.metadata.get("id")) or slugify(title)
        combined = f"{title}\n{body}"
        task_type = infer_type_from_text(combined)
        project = _as_opt_str(post.metadata.get("project"))

        raw_approval = post.metadata.get("approval")
        approval = (
            _as_approval(raw_approval)
            if raw_approval
            else infer_approval(task_type, combined)
        )

        # Try specialized agent inference first, then fall back to type-based routing
        agent = _as_opt_str(post.metadata.get("agent"))
        if not agent:
            agent = infer_agent_from_context(title, body, project)
        if not agent:
            agent = default_agent_for_type(task_type, project)

        # Auto-fill repo from the project registry when not set explicitly
        repo = _as_opt_str(post.metadata.get("repo"))
        if not repo and project:
            from .projects import project_repo

            repo = project_repo(project)

        fm = TaskFrontmatter(
            id=id_val,
            title=title,
            type=task_type,
            status="queued",
            priority=_as_priority(post.metadata.get("priority", "normal")),
            agent=agent,
            approval=approval,
            created=_as_str(post.metadata.get("captured")) or local_date_str(),
            project=project,
            repo=repo,
            org=_as_opt_str(post.metadata.get("org")),
        )

        work_path = PATHS.work / f"{id_val}.md"
        write_task_file(work_path, fm, body)
        inbox_path.unlink()
        moved += 1
        print(f"  triaged → work/{id_val}.md [{task_type}] agent={agent}")

    return moved


def approve_task(
    task_id: str,
    *,
    actor: str | None = None,
    channel: str = "cli",
) -> TaskFile | None:
    from .approvals import (
        as_channel,
        default_cli_actor,
        record_decision,
        task_fingerprint,
    )

    task = find_task_by_id(task_id)
    if not task:
        return None
    fingerprint = task_fingerprint(task)
    who = actor if actor is not None else default_cli_actor()
    # Remember the gate before clearing it so Reject can restore required for
    # both policy-inferred and explicitly frontmatter-gated tasks.
    if task.frontmatter.approval == "required":
        task.frontmatter.gated = True
    task.frontmatter.approval = "auto"
    if task.frontmatter.status == "review":
        task.frontmatter.status = "queued"
    write_task_file(task.path, task.frontmatter, task.body)
    record_decision(
        decision="approved",
        task=task,
        fingerprint=fingerprint,
        actor=who,
        channel=as_channel(channel),
    )
    return task


def complete_task(task_id: str, note: str | None = None) -> TaskFile | None:
    """Mark a task done, appending an optional reviewer note to task body and run log."""
    from .runlogs import latest_run_log

    task = find_task_by_id(task_id)
    if not task:
        return None

    task.frontmatter.status = "done"
    if note:
        task.body = f"{task.body}\n\n## Review note\n\n{note}"
    write_task_file(task.path, task.frontmatter, task.body)

    if note:
        log = latest_run_log(task_id)
        if log:
            with open(log.path, "a", encoding="utf-8") as f:
                f.write(f"\n## Review note\n\n{note}\n")
    return task


def _approval_after_reject(task: TaskFile) -> None:
    """Withdraw a prior Approve; restore required for any previously gated task.

    A task stays/returns to ``approval: required`` when it is already required,
    marked ``gated`` (set by Approve of a required task, or by a prior restore),
    or policy ``infer_approval`` still requires a gate. Genuinely auto tasks stay
    auto. Infer runs on title+body before the rejection note is appended so the
    note cannot influence keyword matching.
    """
    combined = f"{task.frontmatter.title}\n{task.body}"
    if (
        task.frontmatter.approval == "required"
        or task.frontmatter.gated
        or infer_approval(task.frontmatter.type, combined) == "required"
    ):
        task.frontmatter.approval = "required"
        task.frontmatter.gated = True
    else:
        task.frontmatter.approval = "auto"


def reject_task(
    task_id: str,
    reason: str,
    *,
    actor: str | None = None,
    channel: str = "cli",
) -> TaskFile | None:
    """Block a task with a rejection reason, cross-referencing the latest run log.

    Also withdraws any prior Approve so Retry/reopen cannot run a previously
    gated task without a fresh approval. Covers policy-inferred gates and
    explicit ``approval: required`` in frontmatter (via the sticky ``gated``
    flag set on Approve). Genuinely ``auto`` tasks stay ``auto``.

    Clears any stale ``critic_verdict`` so a prior pass/fail cannot linger.
    Takes the per-task lock so an in-flight critic cannot overwrite the Reject.
    """
    import time

    from .approvals import (
        as_channel,
        default_cli_actor,
        record_decision,
        task_fingerprint,
    )
    from .locks import task_lock
    from .markdown import read_task_file
    from .runlogs import latest_run_log

    def _apply(task: TaskFile) -> TaskFile:
        fingerprint = task_fingerprint(task)
        who = actor if actor is not None else default_cli_actor()
        task.frontmatter.status = "blocked"
        task.frontmatter.last_error = f"Rejected: {reason}"
        task.frontmatter.critic_verdict = None
        _approval_after_reject(task)
        log = latest_run_log(task_id)
        log_ref = f" (run: {log.path.name})" if log else ""
        task.body = f"{task.body}\n\n## Rejected\n\n{reason}{log_ref}"
        write_task_file(task.path, task.frontmatter, task.body)
        record_decision(
            decision="rejected",
            task=task,
            fingerprint=fingerprint,
            actor=who,
            channel=as_channel(channel),
            reason=reason,
        )
        return task

    for attempt in range(3):
        with task_lock(task_id) as acquired:
            if acquired:
                task = find_task_by_id(task_id)
                if not task:
                    return None
                try:
                    task = read_task_file(task.path)
                except (OSError, FileNotFoundError):
                    return None
                return _apply(task)
        if attempt < 2:
            time.sleep(0.05)

    task = find_task_by_id(task_id)
    if not task:
        return None
    return _apply(task)


def reopen_task(task_id: str):
    """Return a task to queued if dependencies allow.

    Returns (task, error): task is None if not found; error is a block reason
    when dependencies are unmet (task left unchanged in that case).

    Clears any stale ``critic_verdict`` so a prior pass cannot linger across
    the reopen cycle.
    """
    from .locks import task_lock
    from .markdown import read_task_file

    with task_lock(task_id) as acquired:
        task = find_task_by_id(task_id)
        if not task:
            return None, None
        if acquired:
            try:
                task = read_task_file(task.path)
            except (OSError, FileNotFoundError):
                return None, None

        index = build_task_index(list_work_tasks())
        block_reason = dependencies_satisfied(task, index)
        if block_reason:
            return task, block_reason

        task.frontmatter.status = "queued"
        task.frontmatter.last_error = None
        task.frontmatter.critic_verdict = None
        write_task_file(task.path, task.frontmatter, task.body)
        return task, None


def create_task_from_text(
    text: str,
    *,
    project: str | None = None,
    task_type: str | None = None,
    agent: str | None = None,
    priority: str = "normal",
    title: str | None = None,
    body: str | None = None,
    acceptance: list[str] | None = None,
    ephemeral_spec: dict[str, Any] | None = None,
) -> TaskFile:
    """Create a queued work item, inferring type/agent/repo like triage.

    Used by the clone so the user never has to run capture → triage by hand.
    """
    import re

    from .projects import project_repo, resolve_project_tag

    text = (text or "").strip()
    if not project:
        tag_match = re.search(r"\[([a-z0-9-]+)\]\s*", text, re.IGNORECASE)
        if tag_match:
            tag = tag_match.group(1).lower()
            text = re.sub(
                r"\[([a-z0-9-]+)\]\s*", "", text, count=1, flags=re.IGNORECASE
            ).strip()
            project = resolve_project_tag(tag)

    lines = [line.strip() for line in text.splitlines() if line.strip()]
    resolved_title = (title or (lines[0][:80] if lines else "Untitled"))[:80]
    resolved_body = body if body is not None else text
    combined = f"{resolved_title}\n{resolved_body}"

    resolved_type: TaskType
    if task_type == "code" or task_type == "knowledge" or task_type == "ops":
        resolved_type = task_type
    else:
        resolved_type = infer_type_from_text(combined)
    approval = infer_approval(resolved_type, combined)
    resolved_agent = agent
    if not resolved_agent:
        resolved_agent = infer_agent_from_context(
            resolved_title, resolved_body, project
        )
    if not resolved_agent:
        resolved_agent = default_agent_for_type(resolved_type, project)
    if ephemeral_spec:
        resolved_agent = resolved_agent if agent else "ephemeral"

    repo = project_repo(project) if project else None
    id_val = slugify(resolved_title)
    fm = TaskFrontmatter(
        id=id_val,
        title=resolved_title,
        type=resolved_type,
        status="queued",
        priority=priority if priority in ("low", "normal", "high") else "normal",
        agent=resolved_agent,
        approval=approval,
        created=local_date_str(),
        project=project,
        repo=repo,
        org=project,
        ephemeral_spec=ephemeral_spec,
        acceptance=list(acceptance or []),
    )
    PATHS.work.mkdir(parents=True, exist_ok=True)
    work_path = PATHS.work / f"{id_val}.md"
    write_task_file(work_path, fm, resolved_body)
    return read_task_file(work_path)
