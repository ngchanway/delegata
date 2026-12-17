"""Keep confidential project contents off Telegram."""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from pathlib import Path

from ..paths import PATHS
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

# Rebuild at least this often even when file stats look unchanged.
_CACHE_MAX_AGE_SECONDS = 60.0

FileStat = tuple[int, int, int]  # mtime_ns, size, inode
# Stable marker for a path that does not exist (cacheable).
_MISSING: FileStat = (-1, -1, -1)
# Unstable marker for a stat OSError on an existing path (never cache-hit).
_STAT_ERROR: FileStat = (-2, -2, -2)


@dataclass(frozen=True)
class _CacheKey:
    confidential: tuple[str, ...]
    registry: FileStat
    work_files: tuple[tuple[str, FileStat], ...]


@dataclass
class _CacheEntry:
    key: _CacheKey
    terms: list[str]
    built_at: float


_terms_cache: _CacheEntry | None = None


def clear_cache() -> None:
    """Drop the sensitive-terms cache. Tests call this between fixtures."""
    global _terms_cache
    _terms_cache = None


# Alias kept for callers that prefer a leading underscore.
_clear_cache = clear_cache


def _file_stat(path: Path) -> FileStat:
    """Return (mtime_ns, size, inode), ``_MISSING``, or ``_STAT_ERROR``.

    A missing file is a stable cache key. An ``OSError`` while stating an
    existing path fails safe: callers treat ``_STAT_ERROR`` as a cache miss.
    """
    try:
        st = path.stat()
    except FileNotFoundError:
        return _MISSING
    except OSError:
        return _STAT_ERROR
    try:
        inode = int(getattr(st, "st_ino", 0) or 0)
        return (int(st.st_mtime_ns), int(st.st_size), inode)
    except (OSError, TypeError, ValueError):
        return _STAT_ERROR


def _registry_path() -> Path:
    return PATHS.resolve_layered("projects", "registry.yaml")


def _work_file_stats() -> tuple[tuple[str, FileStat], ...]:
    work = PATHS.work
    try:
        paths = sorted(work.glob("*.md"))
    except OSError:
        return (("*", _STAT_ERROR),)
    entries: list[tuple[str, FileStat]] = []
    for path in paths:
        try:
            name = path.name
        except OSError:
            return (("*", _STAT_ERROR),)
        entries.append((name, _file_stat(path)))
    return tuple(entries)


def _cache_key(settings: TelegramSettings) -> _CacheKey:
    confidential = tuple(
        name.strip().lower() for name in settings.confidential_projects if name.strip()
    )
    return _CacheKey(
        confidential=confidential,
        registry=_file_stat(_registry_path()),
        work_files=_work_file_stats(),
    )


def _key_has_stat_error(key: _CacheKey) -> bool:
    if key.registry == _STAT_ERROR:
        return True
    return any(stat == _STAT_ERROR for _, stat in key.work_files)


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


def _build_sensitive_terms(settings: TelegramSettings) -> list[str]:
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


def sensitive_terms(settings: TelegramSettings | None = None) -> list[str]:
    """Terms that must not appear on Telegram.

    Results are cached on confidential settings plus registry/work-file stats,
    with a 60-second maximum age so new confidential tasks are picked up without
    reparsing on every card. Any ``stat`` error fails safe by rebuilding.
    """
    global _terms_cache
    settings = settings or load_settings()
    key = _cache_key(settings)
    now = time.monotonic()
    cached = _terms_cache
    if (
        cached is not None
        and cached.key == key
        and (now - cached.built_at) < _CACHE_MAX_AGE_SECONDS
        # Stat errors fail safe: never serve a hit built on _STAT_ERROR.
        and not _key_has_stat_error(key)
    ):
        return list(cached.terms)
    terms = _build_sensitive_terms(settings)
    # Only remember a clean key; an erroring key must rebuild next time.
    if not _key_has_stat_error(key):
        _terms_cache = _CacheEntry(key=key, terms=list(terms), built_at=now)
    else:
        _terms_cache = None
    return terms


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
