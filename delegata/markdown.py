import datetime
import re
from pathlib import Path

import frontmatter

from .types import (
    Approval,
    CriticVerdict,
    Priority,
    TaskFile,
    TaskFrontmatter,
    TaskStatus,
    TaskType,
)


def _as_list(value: object) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return [str(item) for item in value]
    return []


def _as_str(value: object, default: str = "") -> str:
    if value is None:
        return default
    return str(value)


def _as_opt_str(value: object) -> str | None:
    if value is None:
        return None
    return str(value)


def _as_task_type(value: object) -> TaskType:
    text = _as_str(value, "knowledge")
    if text == "code" or text == "knowledge" or text == "ops":
        return text
    return "knowledge"


def _as_status(value: object) -> TaskStatus:
    text = _as_str(value, "queued")
    if text in ("inbox", "queued", "running", "review", "done", "blocked"):
        return text
    return "queued"


def _as_priority(value: object) -> Priority:
    text = _as_str(value, "normal")
    if text in ("low", "normal", "high"):
        return text
    return "normal"


def _as_approval(value: object) -> Approval:
    text = _as_str(value, "auto")
    if text in ("required", "auto"):
        return text
    return "auto"


def _as_critic_verdict(value: object) -> CriticVerdict | None:
    if value is None:
        return None
    text = _as_str(value)
    if (
        text == "pending"
        or text == "grading"
        or text == "passed"
        or text == "failed"
        or text == "unavailable"
    ):
        return text
    return None


def read_task_file(path: str | Path) -> TaskFile:
    filepath = Path(path)
    post = frontmatter.load(filepath)
    meta: dict[str, object] = dict(post.metadata)

    depends_on = _as_list(meta.get("depends_on", []))
    integrations = _as_list(meta.get("integrations", []))
    acceptance = _as_list(meta.get("acceptance", []))
    ephemeral_spec = meta.get("ephemeral_spec")
    if not isinstance(ephemeral_spec, dict):
        ephemeral_spec = None

    fm = TaskFrontmatter(
        id=_as_str(meta.get("id", "")),
        title=_as_str(meta.get("title", "")),
        type=_as_task_type(meta.get("type", "knowledge")),
        status=_as_status(meta.get("status", "queued")),
        priority=_as_priority(meta.get("priority", "normal")),
        agent=_as_str(meta.get("agent", "")),
        approval=_as_approval(meta.get("approval", "auto")),
        created=_as_str(meta.get("created", "")),
        gated=bool(meta.get("gated", False)),
        project=_as_opt_str(meta.get("project")),
        repo=_as_opt_str(meta.get("repo")),
        org=_as_opt_str(meta.get("org")),
        last_run=_as_opt_str(meta.get("last_run")),
        last_error=_as_opt_str(meta.get("last_error")),
        depends_on=depends_on,
        investor_visible=bool(meta.get("investor_visible", False)),
        trello_card_id=_as_opt_str(meta.get("trello_card_id")),
        trello_card_url=_as_opt_str(meta.get("trello_card_url")),
        integrations=integrations,
        ephemeral_spec=ephemeral_spec,
        acceptance=acceptance,
        critic_verdict=_as_critic_verdict(meta.get("critic_verdict")),
    )

    return TaskFile(path=str(filepath), frontmatter=fm, body=post.content.strip())


def write_task_file(path: str | Path, fm: TaskFrontmatter, body: str) -> None:
    filepath = Path(path)
    metadata: dict[str, object] = {
        "id": fm.id,
        "title": fm.title,
        "type": fm.type,
        "status": fm.status,
        "priority": fm.priority,
        "agent": fm.agent,
        "approval": fm.approval,
        "created": fm.created,
    }
    if fm.gated:
        metadata["gated"] = True
    if fm.project is not None:
        metadata["project"] = fm.project
    if fm.repo is not None:
        metadata["repo"] = fm.repo
    if fm.org is not None:
        metadata["org"] = fm.org
    if fm.last_run is not None:
        metadata["last_run"] = fm.last_run
    if fm.last_error is not None:
        metadata["last_error"] = fm.last_error
    if fm.depends_on:
        metadata["depends_on"] = fm.depends_on
    if fm.investor_visible:
        metadata["investor_visible"] = fm.investor_visible
    if fm.trello_card_id is not None:
        metadata["trello_card_id"] = fm.trello_card_id
    if fm.trello_card_url is not None:
        metadata["trello_card_url"] = fm.trello_card_url
    if fm.integrations:
        metadata["integrations"] = fm.integrations
    if fm.ephemeral_spec:
        metadata["ephemeral_spec"] = fm.ephemeral_spec
    if fm.acceptance:
        metadata["acceptance"] = fm.acceptance
    if fm.critic_verdict is not None:
        metadata["critic_verdict"] = fm.critic_verdict

    post = frontmatter.Post(body.strip() + "\n", handler=None, **metadata)
    filepath.write_text(frontmatter.dumps(post), encoding="utf-8")


def local_date_str() -> str:
    """Calendar date in the local timezone (for task ids and created stamps)."""
    return datetime.datetime.now().date().isoformat()


def slugify(text: str) -> str:
    date_str = local_date_str()
    slug = text.lower()
    slug = re.sub(r"[^a-z0-9]+", "-", slug)
    slug = slug.strip("-")
    slug = slug[:48]
    return f"{date_str}-{slug or 'capture'}"
