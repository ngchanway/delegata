"""Local SQLite FTS5 search over memory, work, runs, and session summaries.

The index file lives under ``$DELEGATA_HOME`` (never in the repo). Indexing
and search are read-only over source trees, fail closed for confidential
content (same rules as the Telegram redactor), and use parameterized SQL
only. Zero runtime dependencies beyond the Python stdlib.
"""

from __future__ import annotations

import json
import os
import sqlite3
import tempfile
from collections.abc import Iterable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Literal

from .paths import PATHS
from .runlogs import list_run_logs
from .tasks import find_task_by_id, list_work_tasks

Kind = Literal["memory", "work", "runs", "sessions"]
KINDS: tuple[Kind, ...] = ("memory", "work", "runs", "sessions")

INDEX_NAME = "memory_index.sqlite"
_SCHEMA_VERSION = 1


class MemoryIndexError(Exception):
    """Base error for the memory search index."""


class InvalidQueryError(MemoryIndexError):
    """User query could not be turned into a safe FTS5 MATCH expression."""


@dataclass(frozen=True)
class IndexDocument:
    kind: Kind
    relpath: str
    title: str
    body: str


@dataclass(frozen=True)
class SearchHit:
    kind: Kind
    path: str
    title: str
    snippet: str
    rank: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class RebuildStats:
    documents: int
    by_kind: dict[str, int]
    index_path: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def index_path() -> Path:
    """Resolved path to the SQLite index under ``$DELEGATA_HOME``."""
    try:
        home = PATHS.home.resolve()
    except OSError as exc:
        raise MemoryIndexError(f"Cannot resolve DELEGATA_HOME: {exc}") from exc
    dest = (home / INDEX_NAME).resolve()
    if not dest.is_relative_to(home):
        raise MemoryIndexError("Memory index path escapes DELEGATA_HOME")
    return dest


def prepare_fts_query(raw: str) -> str:
    """Turn a user string into a safe FTS5 MATCH query (AND of quoted tokens).

    Each whitespace-separated token is double-quoted so FTS5 operators and
    punctuation are treated as literals. Raises ``InvalidQueryError`` when the
    query is empty or yields no searchable tokens.
    """
    text = (raw or "").strip()
    if not text:
        raise InvalidQueryError("Search query is empty")

    tokens: list[str] = []
    for part in text.split():
        cleaned = part.strip()
        if not cleaned:
            continue
        # FTS5 string literals escape " by doubling.
        escaped = cleaned.replace('"', '""')
        tokens.append(f'"{escaped}"')
    if not tokens:
        raise InvalidQueryError("Search query has no searchable tokens")
    return " AND ".join(tokens)


def _redact_module():
    """Lazy import so tests can patch telegram.redact without cycles."""
    from .telegram import redact as redact_mod

    return redact_mod


def _is_confidential_task(task) -> bool:
    redact = _redact_module()
    try:
        return bool(redact.task_is_confidential(task))
    except Exception:  # noqa: BLE001 — fail closed
        return True


def _contains_sensitive(text: str) -> bool:
    redact = _redact_module()
    try:
        return bool(redact.contains_sensitive(text))
    except Exception:  # noqa: BLE001 — fail closed
        return True


def _redact_output(text: str) -> str:
    redact = _redact_module()
    try:
        return redact.redact_text(text)
    except Exception:  # noqa: BLE001 — fail closed
        return redact.GENERIC_WITHHELD


def _is_withheld(text: str) -> bool:
    return text == _redact_module().GENERIC_WITHHELD


def _any_sensitive(*parts: str) -> bool:
    """True when any non-empty part triggers the Telegram redactor."""
    for part in parts:
        if part and _contains_sensitive(part):
            return True
    return False


def _home_resolved() -> Path | None:
    try:
        return PATHS.home.resolve()
    except OSError:
        return None


def _allowed_state_root(root: Path, state_name: str) -> Path | None:
    """Resolve ``root`` when it is safe to index; otherwise ``None``.

    Production state dirs must resolve under ``$DELEGATA_HOME`` so a top-level
    symlink (e.g. ``memory`` → ``/elsewhere``) is refused. Tests that redirect
    ``PATHS.<name>`` keep confinement to that redirected tree only.
    """
    try:
        root_resolved = root.resolve()
    except OSError:
        return None
    if not root_resolved.is_dir():
        return None
    home = _home_resolved()
    if home is None:
        return None
    if PATHS.is_redirected(state_name):
        return root_resolved
    if not root_resolved.is_relative_to(home):
        return None
    return root_resolved


def _confined_files(
    root: Path, *, state_name: str, pattern: str = "*.md"
) -> list[Path]:
    """List files under ``root``, refusing symlink / traversal escapes."""
    root_resolved = _allowed_state_root(root, state_name)
    if root_resolved is None:
        return []
    try:
        candidates = sorted(root_resolved.glob(pattern))
    except OSError:
        return []
    out: list[Path] = []
    for path in candidates:
        try:
            name = path.name
        except OSError:
            continue
        if name.startswith("."):
            continue
        try:
            resolved = path.resolve()
        except OSError:
            continue
        if not resolved.is_file():
            continue
        if not resolved.is_relative_to(root_resolved):
            continue
        out.append(resolved)
    return out


def _read_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


def _sqlite_ro_uri(path: Path) -> str:
    """Read-only SQLite URI that survives ``#``, ``?``, and ``%`` in the path."""
    return f"{path.resolve().as_uri()}?mode=ro"


def _collect_memory() -> list[IndexDocument]:
    docs: list[IndexDocument] = []
    for path in _confined_files(PATHS.memory, state_name="memory"):
        text = _read_text(path)
        if text is None:
            continue
        title = path.stem
        if _any_sensitive(text, title, path.name):
            continue
        docs.append(
            IndexDocument(
                kind="memory",
                relpath=f"memory/{path.name}",
                title=title,
                body=text,
            )
        )
    return docs


def _collect_work() -> list[IndexDocument]:
    docs: list[IndexDocument] = []
    work_root = _allowed_state_root(PATHS.work, "work")
    if work_root is None:
        return docs
    for task in list_work_tasks():
        if _is_confidential_task(task):
            continue
        try:
            path = Path(task.path).resolve()
        except OSError:
            continue
        if not path.is_relative_to(work_root):
            continue
        title = task.frontmatter.title or task.frontmatter.id
        body = f"{title}\n{task.frontmatter.id}\n{task.body}"
        if task.frontmatter.project:
            body = f"{body}\nproject:{task.frontmatter.project}"
        if _any_sensitive(body, title, path.name):
            continue
        docs.append(
            IndexDocument(
                kind="work",
                relpath=f"work/{path.name}",
                title=title,
                body=body,
            )
        )
    return docs


def _collect_runs() -> list[IndexDocument]:
    docs: list[IndexDocument] = []
    runs_root = _allowed_state_root(PATHS.runs, "runs")
    if runs_root is None:
        return docs
    for log in list_run_logs():
        try:
            path = Path(log.path).resolve()
        except OSError:
            continue
        if not path.is_file() or not path.is_relative_to(runs_root):
            continue
        if log.task_id:
            task = find_task_by_id(log.task_id)
            if task is not None and _is_confidential_task(task):
                continue
        text = _read_text(path)
        if text is None:
            continue
        title = log.run_id or log.task_id or path.stem
        if _any_sensitive(text, title, path.name):
            continue
        docs.append(
            IndexDocument(
                kind="runs",
                relpath=f"runs/{path.name}",
                title=title,
                body=text,
            )
        )
    return docs


def _session_body(raw: str) -> tuple[str, str]:
    """Return ``(title, searchable_body)`` for a session markdown file."""
    title = "session"
    payload = raw
    if raw.startswith("---"):
        parts = raw.split("---", 2)
        if len(parts) >= 3:
            meta_lines = parts[1].strip().splitlines()
            meta: dict[str, str] = {}
            for line in meta_lines:
                if ":" in line:
                    key, _, value = line.partition(":")
                    meta[key.strip()] = value.strip()
            title = meta.get("session_id") or title
            bits = [
                f"{key}: {meta[key]}"
                for key in ("session_id", "engine", "model", "turns", "cost_usd")
                if key in meta
            ]
            payload = parts[2]
            header = "\n".join(bits)
        else:
            header = ""
    else:
        header = ""

    texts: list[str] = []
    try:
        messages = json.loads(payload.strip() or "[]")
    except json.JSONDecodeError:
        body = payload.strip()
        return title, f"{header}\n{body}".strip()

    if isinstance(messages, list):
        for msg in messages:
            if not isinstance(msg, dict):
                continue
            role = str(msg.get("role") or "")
            content = msg.get("content")
            if isinstance(content, str):
                texts.append(f"{role}: {content}")
            elif isinstance(content, list):
                for block in content:
                    if isinstance(block, dict) and block.get("type") == "text":
                        texts.append(f"{role}: {block.get('text') or ''}")
                    elif isinstance(block, str):
                        texts.append(f"{role}: {block}")
    body = "\n".join(texts)
    return title, f"{header}\n{body}".strip()


def _collect_sessions() -> list[IndexDocument]:
    docs: list[IndexDocument] = []
    for path in _confined_files(PATHS.sessions, state_name="sessions"):
        raw = _read_text(path)
        if raw is None:
            continue
        title, body = _session_body(raw)
        if not body:
            continue
        if _any_sensitive(body, title, path.name):
            continue
        docs.append(
            IndexDocument(
                kind="sessions",
                relpath=f"sessions/{path.name}",
                title=title,
                body=body,
            )
        )
    return docs


def collect_documents(
    kinds: Iterable[Kind] | None = None,
) -> list[IndexDocument]:
    """Gather indexable documents, skipping confidential / sensitive content."""
    wanted = set(kinds) if kinds is not None else set(KINDS)
    docs: list[IndexDocument] = []
    if "memory" in wanted:
        docs.extend(_collect_memory())
    if "work" in wanted:
        docs.extend(_collect_work())
    if "runs" in wanted:
        docs.extend(_collect_runs())
    if "sessions" in wanted:
        docs.extend(_collect_sessions())
    return docs


def _init_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        PRAGMA journal_mode = DELETE;
        CREATE TABLE IF NOT EXISTS meta (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );
        CREATE VIRTUAL TABLE IF NOT EXISTS memory_fts USING fts5(
            kind UNINDEXED,
            relpath UNINDEXED,
            title,
            body,
            tokenize = 'unicode61 remove_diacritics 2'
        );
        """
    )
    conn.execute(
        "INSERT OR REPLACE INTO meta(key, value) VALUES ('schema_version', ?)",
        (str(_SCHEMA_VERSION),),
    )


def _unlink_index_files(path: Path) -> None:
    """Remove a SQLite DB and its sidecar files."""
    for candidate in (
        path,
        Path(str(path) + "-wal"),
        Path(str(path) + "-shm"),
        Path(str(path) + "-journal"),
    ):
        try:
            candidate.unlink(missing_ok=True)
        except OSError:
            pass


def _validate_kind(kind: str | None) -> Kind | None:
    if kind is None or kind == "":
        return None
    normalized = kind.strip().lower()
    if normalized not in KINDS:
        raise MemoryIndexError(f"Unknown kind {kind!r}. Valid: {', '.join(KINDS)}")
    return normalized  # type: ignore[return-value]


def rebuild_index(*, kinds: Iterable[Kind] | None = None) -> RebuildStats:
    """Atomically rebuild the FTS5 index under ``$DELEGATA_HOME``."""
    final = index_path()
    home = final.parent
    try:
        home.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise MemoryIndexError(f"Cannot create DELEGATA_HOME: {exc}") from exc

    # Unique per call so concurrent rebuilds in the same process never collide.
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{INDEX_NAME}.",
        suffix=".tmp",
        dir=home,
    )
    os.close(fd)
    tmp = Path(tmp_name)

    docs = collect_documents(kinds=kinds)
    try:
        conn = sqlite3.connect(tmp)
        try:
            _init_schema(conn)
            conn.execute("DELETE FROM memory_fts")
            conn.executemany(
                "INSERT INTO memory_fts(kind, relpath, title, body) "
                "VALUES (?, ?, ?, ?)",
                [(d.kind, d.relpath, d.title, d.body) for d in docs],
            )
            conn.commit()
        finally:
            conn.close()
        os.replace(tmp, final)
    except Exception:
        _unlink_index_files(tmp)
        raise

    by_kind: dict[str, int] = {k: 0 for k in KINDS}
    for doc in docs:
        by_kind[doc.kind] = by_kind.get(doc.kind, 0) + 1
    return RebuildStats(
        documents=len(docs),
        by_kind=by_kind,
        index_path=str(final),
    )


def _schema_ok(conn: sqlite3.Connection) -> bool:
    try:
        row = conn.execute(
            "SELECT value FROM meta WHERE key = 'schema_version'"
        ).fetchone()
        if row is None or str(row[0]) != str(_SCHEMA_VERSION):
            return False
        conn.execute("SELECT kind, relpath, title, body FROM memory_fts LIMIT 0")
        return True
    except sqlite3.Error:
        return False


def _open_index(*, rebuild_if_needed: bool = True) -> sqlite3.Connection:
    path = index_path()
    if not path.exists():
        if not rebuild_if_needed:
            raise MemoryIndexError(f"Memory index missing: {path}")
        rebuild_index()
        path = index_path()

    try:
        conn = sqlite3.connect(_sqlite_ro_uri(path), uri=True)
    except sqlite3.Error:
        # Corrupt or unreadable — rebuild when allowed.
        if not rebuild_if_needed:
            raise MemoryIndexError(f"Memory index unreadable: {path}") from None
        _unlink_index_files(path)
        rebuild_index()
        conn = sqlite3.connect(_sqlite_ro_uri(index_path()), uri=True)

    if not _schema_ok(conn):
        conn.close()
        if not rebuild_if_needed:
            raise MemoryIndexError(f"Memory index schema invalid: {path}")
        _unlink_index_files(path)
        rebuild_index()
        conn = sqlite3.connect(_sqlite_ro_uri(index_path()), uri=True)
        if not _schema_ok(conn):
            conn.close()
            raise MemoryIndexError("Memory index rebuild produced an invalid schema")
    return conn


def search(
    query: str,
    *,
    limit: int = 20,
    kind: str | None = None,
    rebuild: bool = False,
) -> list[SearchHit]:
    """Search the local FTS5 index. Rebuilds on demand or when the DB is bad."""
    if limit < 1:
        raise MemoryIndexError("limit must be >= 1")
    if limit > 500:
        raise MemoryIndexError("limit must be <= 500")

    kind_filter = _validate_kind(kind)
    match_query = prepare_fts_query(query)

    if rebuild or not index_path().exists():
        rebuild_index()

    conn = _open_index(rebuild_if_needed=True)
    try:
        sql = (
            "SELECT kind, relpath, title, "
            "snippet(memory_fts, 3, '', '', '…', 32) AS snip, "
            "rank "
            "FROM memory_fts WHERE memory_fts MATCH ? "
        )
        params: list[Any] = [match_query]
        if kind_filter is not None:
            sql += "AND kind = ? "
            params.append(kind_filter)
        sql += "ORDER BY rank LIMIT ?"
        params.append(limit)

        try:
            rows = conn.execute(sql, params).fetchall()
        except sqlite3.OperationalError as exc:
            message = str(exc).lower()
            if "fts5" in message or "syntax" in message or "match" in message:
                raise InvalidQueryError(
                    "Invalid search query for FTS5 "
                    "(try simpler words without bare operators)"
                ) from None
            # Unexpected DB error: rebuild once, then fail cleanly.
            conn.close()
            _unlink_index_files(index_path())
            rebuild_index()
            conn = _open_index(rebuild_if_needed=False)
            try:
                rows = conn.execute(sql, params).fetchall()
            except sqlite3.OperationalError:
                raise InvalidQueryError(
                    "Invalid search query for FTS5 "
                    "(try simpler words without bare operators)"
                ) from None

        hits: list[SearchHit] = []
        for kind_v, relpath, title, snip, rank in rows:
            safe_title = _redact_output(str(title or ""))
            safe_snip = _redact_output(str(snip or ""))
            # Defense in depth: never return a redacted/withheld hit as a match.
            if _is_withheld(safe_title) or _is_withheld(safe_snip):
                continue
            hits.append(
                SearchHit(
                    kind=kind_v,  # type: ignore[arg-type]
                    path=str(relpath),
                    title=safe_title,
                    snippet=safe_snip,
                    rank=float(rank) if rank is not None else None,
                )
            )
        return hits
    finally:
        conn.close()


def ensure_index(*, force: bool = False) -> RebuildStats | None:
    """Rebuild when missing/corrupt, or when ``force`` is true."""
    path = index_path()
    if force or not path.exists():
        return rebuild_index()
    try:
        conn = _open_index(rebuild_if_needed=False)
        conn.close()
    except MemoryIndexError:
        _unlink_index_files(path)
        return rebuild_index()
    return None
