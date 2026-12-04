"""Keep confidential project contents off Telegram."""

from __future__ import annotations

import re

from ..projects import load_project_registry
from ..tasks import list_work_tasks
from ..types import TaskFile
from .config import TelegramSettings, load_settings

GENERIC_WITHHELD = (
    "This update is about a confidential project. Details stay on this machine."
)

_SKIP_LINES = {
    "source: telegram",
    "---",
    "## capture",
}


def _flagged(entry: object) -> bool:
    if not isinstance(entry, dict):
        return False
    if entry.get("confidential") is True or entry.get("redact") is True:
        return True
    visibility = str(entry.get("visibility") or "").lower()
    return visibility in {"private", "confidential"}


def confidential_names(settings: TelegramSettings | None = None) -> set[str]:
    settings = settings or load_settings()
    names = {
        name.strip().lower() for name in settings.confidential_projects if name.strip()
    }
    for name, entry in load_project_registry().items():
        if not _flagged(entry):
            continue
        names.add(str(name).lower())
        for alias in (entry or {}).get("aliases", []) or []:
            names.add(str(alias).lower())
    return {name for name in names if name}


def task_is_confidential(
    task: TaskFile, settings: TelegramSettings | None = None
) -> bool:
    settings = settings or load_settings()
    names = confidential_names(settings)
    registry = load_project_registry()
    candidates = [
        (task.frontmatter.project or "").lower(),
        (task.frontmatter.org or "").lower(),
    ]
    for key in candidates:
        if not key:
            continue
        if key in names:
            return True
        entry = registry.get(key)
        if _flagged(entry):
            return True
        for name, candidate in registry.items():
            aliases = [
                str(alias).lower() for alias in (candidate or {}).get("aliases", [])
            ]
            if key == str(name).lower() or key in aliases:
                if _flagged(candidate):
                    return True
    return False


def _term_in(text: str, term: str) -> bool:
    if len(term) < 4:
        return False
    if len(term) < 12:
        return (
            re.search(rf"(?<!\w){re.escape(term)}(?!\w)", text, re.IGNORECASE)
            is not None
        )
    return term.lower() in text.lower()


def sensitive_terms(settings: TelegramSettings | None = None) -> list[str]:
    settings = settings or load_settings()
    terms: list[str] = []
    registry = load_project_registry()
    flagged: set[str] = set()
    for name, entry in registry.items():
        if not _flagged(entry):
            continue
        flagged.add(str(name).lower())
        terms.append(str(name))
        for alias in (entry or {}).get("aliases", []) or []:
            terms.append(str(alias))
            flagged.add(str(alias).lower())
        repo = (entry or {}).get("repo")
        if repo:
            terms.append(str(repo))
    for name in settings.confidential_projects:
        terms.append(name)
        flagged.add(name.lower())
    for task in list_work_tasks():
        if not task_is_confidential(task, settings):
            continue
        terms.append(task.frontmatter.title)
        terms.append(task.frontmatter.id)
        if task.frontmatter.project:
            terms.append(task.frontmatter.project)
        if task.frontmatter.repo:
            terms.append(task.frontmatter.repo)
        for line in task.body.splitlines():
            cleaned = line.strip()
            if len(cleaned) >= 12 and cleaned.lower() not in _SKIP_LINES:
                terms.append(cleaned)
    return [term for term in terms if term and len(term.strip()) >= 4]


def contains_sensitive(text: str, settings: TelegramSettings | None = None) -> bool:
    for term in sensitive_terms(settings):
        if _term_in(text, term.strip()):
            return True
    return False


def redact_text(
    text: str,
    *,
    replacement: str = GENERIC_WITHHELD,
    settings: TelegramSettings | None = None,
) -> str:
    if contains_sensitive(text, settings):
        return replacement
    return text
