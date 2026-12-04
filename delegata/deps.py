"""Shared task dependency resolution.

Single source of truth for dependency checks, used by both the queue
(tasks.find_next_queued_task) and pre-run policy gates
(policy.task_blocked_by_policy).
"""

from .types import TaskFile


def build_task_index(tasks: list[TaskFile]) -> dict[str, TaskFile]:
    return {t.frontmatter.id: t for t in tasks}


def dependencies_satisfied(task: TaskFile, index: dict[str, TaskFile]) -> str | None:
    """Return a human-readable block reason if any dependency is unmet, else None."""
    for dep_id in task.frontmatter.depends_on:
        dep = index.get(dep_id)
        if not dep:
            return f"Blocked: Dependency task '{dep_id}' not found"
        if dep.frontmatter.status == "blocked":
            return f"Blocked: Prerequisite task '{dep_id}' failed/blocked"
        if dep.frontmatter.status != "done":
            return (
                f"Blocked: Prerequisite task '{dep_id}' is not completed "
                f"(status: {dep.frontmatter.status})"
            )
    return None
