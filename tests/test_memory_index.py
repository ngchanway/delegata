"""SQLite FTS5 memory search: indexing, redaction, recovery, CLI, clone tool."""

from __future__ import annotations

import json
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import pytest
import yaml
from click.testing import CliRunner
from delegata.cli.main import main as cli_main
from delegata.clone_tools import (
    SEARCH_MEMORY_LIMIT_MAX,
    SEARCH_MEMORY_TEXT_MAX,
    TOOLS,
    ToolContext,
    execute_tool,
)
from delegata.markdown import write_task_file
from delegata.memory_index import (
    INDEX_NAME,
    InvalidQueryError,
    MemoryIndexError,
    collect_documents,
    index_path,
    prepare_fts_query,
    rebuild_index,
    search,
)
from delegata.paths import PATHS
from delegata.tasks import create_task_from_text
from delegata.telegram.config import write_settings_file
from delegata.telegram.redact import GENERIC_WITHHELD, clear_cache


def _settings(**extra: object) -> None:
    payload: dict[str, object] = {
        "allowlist": [1],
        "timezone": "UTC",
        "briefing_time": "08:00",
        "quiet_start": "23:00",
        "quiet_end": "07:00",
        "confidential_projects": [],
    }
    payload.update(extra)
    write_settings_file(payload)
    clear_cache()


def _write_registry(tmp_paths: Path, projects: dict[str, object]) -> None:
    registry = tmp_paths / "projects" / "registry.yaml"
    registry.parent.mkdir(parents=True, exist_ok=True)
    registry.write_text(
        yaml.safe_dump({"projects": projects}, sort_keys=False),
        encoding="utf-8",
    )
    clear_cache()


def _write_run_log(
    task_id: str,
    *,
    body: str = "Run completed with zebra-outcome note.",
    status: str = "completed",
) -> Path:
    path = PATHS.runs / f"{task_id}-2026-06-01T12-00-00.md"
    path.write_text(
        f"""---
task_id: {task_id}
run_id: {task_id}-run1
status: {status}
created: 2026-06-01T12:00:00+00:00
engine: local
model: n/a
cost_usd: 0.0
---

{body}
""",
        encoding="utf-8",
    )
    return path


def _write_session(
    session_id: str,
    *,
    user_text: str = "Remember the plum-protocol checklist",
) -> Path:
    path = PATHS.sessions / f"{session_id}.md"
    messages = [
        {"role": "user", "content": user_text},
        {"role": "assistant", "content": "Noted the plum-protocol checklist."},
    ]
    path.write_text(
        "\n".join(
            [
                "---",
                f"session_id: {session_id}",
                "engine: claude",
                "model: sonnet",
                "cost_usd: 0.0100",
                "turns: 1",
                "---",
                "",
                json.dumps(messages, indent=2),
                "",
            ]
        ),
        encoding="utf-8",
    )
    return path


def _seed_public_corpus(tmp_paths: Path) -> None:
    _settings()
    (PATHS.memory / "identity.md").write_text(
        "# Identity\n\nPrefers maple-notebook summaries.\n",
        encoding="utf-8",
    )
    (PATHS.memory / "decisions.md").write_text(
        "# Decisions\n\nChose offline FTS for local search.\n",
        encoding="utf-8",
    )
    task = create_task_from_text(
        "Document the cedar-bridge API surface",
        title="Cedar bridge docs",
        project="open-lab",
    )
    task.body = f"{task.body}\nInclude cedar-bridge auth examples."
    write_task_file(task.path, task.frontmatter, task.body)
    _write_run_log(task.frontmatter.id, body="Engine finished cedar-bridge draft.")
    _write_session("sess-public-001")


@pytest.mark.asyncio
async def test_search_indexes_memory_work_runs_sessions(tmp_paths):
    _seed_public_corpus(tmp_paths)
    stats = rebuild_index()
    assert stats.documents >= 4
    assert stats.by_kind["memory"] >= 1
    assert stats.by_kind["work"] >= 1
    assert stats.by_kind["runs"] >= 1
    assert stats.by_kind["sessions"] >= 1
    assert Path(stats.index_path).name == INDEX_NAME
    assert Path(stats.index_path).is_relative_to(PATHS.home.resolve())

    memory_hits = search("maple-notebook", kind="memory")
    assert memory_hits
    assert all(h.kind == "memory" for h in memory_hits)
    assert "maple-notebook" in memory_hits[0].snippet.lower()

    work_hits = search("cedar-bridge", kind="work")
    assert work_hits
    assert work_hits[0].kind == "work"

    run_hits = search("cedar-bridge", kind="runs")
    assert run_hits
    assert run_hits[0].kind == "runs"

    session_hits = search("plum-protocol", kind="sessions")
    assert session_hits
    assert session_hits[0].kind == "sessions"


def test_confidential_task_excluded_from_index_and_snippets(tmp_paths):
    _settings(confidential_projects=["client-alpha"])
    (PATHS.memory / "preferences.md").write_text(
        "# Preferences\n\nLikes public-quartz notes.\n",
        encoding="utf-8",
    )
    secret = create_task_from_text(
        "Prepare neon-secret deal memo for client-alpha",
        project="client-alpha",
        title="Neon secret memo",
    )
    secret.body = f"{secret.body}\nneon-secret clause forever"
    write_task_file(secret.path, secret.frontmatter, secret.body)
    assert "neon-secret" in secret.body

    public = create_task_from_text(
        "Write public-quartz onboarding guide",
        project="open-lab",
        title="Public quartz guide",
    )
    write_task_file(public.path, public.frontmatter, public.body)
    _write_run_log(
        secret.frontmatter.id,
        body="Run leaked neon-secret into the log by mistake.",
    )
    _write_run_log(
        public.frontmatter.id,
        body="Run finished public-quartz draft cleanly.",
    )

    rebuild_index()
    docs = collect_documents()
    blob = "\n".join(f"{d.title}\n{d.body}" for d in docs).lower()
    assert "neon-secret" not in blob
    assert "client-alpha" not in blob
    assert "public-quartz" in blob

    secret_hits = search("neon-secret")
    assert secret_hits == []
    project_hits = search("client-alpha")
    assert project_hits == []
    public_hits = search("public-quartz")
    assert public_hits
    for hit in public_hits:
        assert "neon-secret" not in hit.snippet.lower()
        assert "client-alpha" not in hit.snippet.lower()
        assert hit.snippet != GENERIC_WITHHELD


def test_registry_confidential_flag_excludes_task(tmp_paths):
    _settings()
    _write_registry(
        tmp_paths,
        {
            "quiet-org": {
                "aliases": ["qo"],
                "visibility": "confidential",
            }
        },
    )
    task = create_task_from_text(
        "Draft quiet-org stakeholder brief with ember-token",
        project="quiet-org",
        title="Ember token brief",
    )
    write_task_file(task.path, task.frontmatter, task.body)
    rebuild_index()
    assert search("ember-token") == []
    assert search("quiet-org") == []


def test_sensitive_memory_and_session_skipped(tmp_paths):
    _settings(confidential_projects=["client-alpha"])
    (PATHS.memory / "people.md").write_text(
        "# People\n\nContact at client-alpha for approvals.\n",
        encoding="utf-8",
    )
    (PATHS.memory / "identity.md").write_text(
        "# Identity\n\nUses safe-willow tone.\n",
        encoding="utf-8",
    )
    _write_session(
        "sess-sensitive",
        user_text="Talk about client-alpha roadmap next",
    )
    _write_session(
        "sess-safe",
        user_text="Remember the safe-willow checklist",
    )
    rebuild_index()
    assert search("client-alpha") == []
    assert search("safe-willow")
    kinds = {d.kind for d in collect_documents() if "safe-willow" in d.body}
    assert "memory" in kinds
    assert "sessions" in kinds


def test_rebuild_recovers_from_missing_and_corrupt_index(tmp_paths):
    _seed_public_corpus(tmp_paths)
    path = index_path()
    assert not path.exists()
    hits = search("maple-notebook")
    assert hits
    assert path.is_file()

    path.write_bytes(b"not a sqlite database at all")
    hits = search("cedar-bridge")
    assert hits
    assert path.is_file()

    # Truncated / empty file
    path.write_bytes(b"")
    stats = rebuild_index()
    assert stats.documents >= 1
    assert search("plum-protocol")


def test_malformed_fts_query_is_clean_error(tmp_paths):
    _seed_public_corpus(tmp_paths)
    rebuild_index()

    with pytest.raises(InvalidQueryError):
        prepare_fts_query("   ")
    with pytest.raises(InvalidQueryError):
        search("")

    # Special characters must not raise raw sqlite tracebacks.
    hits = search('cedar-bridge " AND (')
    assert isinstance(hits, list)

    hits = search("maple-notebook^^^")
    assert isinstance(hits, list)


def test_path_confinement_skips_symlink_escape(tmp_paths, tmp_path):
    _settings()
    outside = tmp_path / "outside-secret.md"
    outside.write_text("escape-token should never be indexed\n", encoding="utf-8")
    link = PATHS.memory / "identity.md"
    link.symlink_to(outside)
    (PATHS.memory / "preferences.md").write_text(
        "# Preferences\n\nKeeps in-tree-token notes.\n",
        encoding="utf-8",
    )
    rebuild_index()
    assert search("escape-token") == []
    assert search("in-tree-token")


def test_kind_filter_and_limit(tmp_paths):
    _seed_public_corpus(tmp_paths)
    rebuild_index()
    with pytest.raises(MemoryIndexError):
        search("cedar", kind="drafts")
    with pytest.raises(MemoryIndexError):
        search("cedar", limit=0)

    hits = search("cedar-bridge", kind="work", limit=1)
    assert len(hits) <= 1
    assert all(h.kind == "work" for h in hits)


def test_cli_memory_search_and_reindex(tmp_paths):
    _seed_public_corpus(tmp_paths)
    runner = CliRunner()

    reindex = runner.invoke(cli_main, ["memory", "reindex", "--json"])
    assert reindex.exit_code == 0, reindex.output
    payload = json.loads(reindex.output)
    assert payload["documents"] >= 1
    assert INDEX_NAME in payload["index_path"]

    result = runner.invoke(
        cli_main,
        ["memory", "search", "maple-notebook", "--json", "--kind", "memory"],
    )
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert data["hits"]
    assert data["hits"][0]["kind"] == "memory"

    empty = runner.invoke(cli_main, ["memory", "search", "zzz-no-such-token-zzz"])
    assert empty.exit_code == 0
    assert "No matches" in empty.output

    bad = runner.invoke(cli_main, ["memory", "search", "   "])
    assert bad.exit_code == 2
    assert "Invalid query" in bad.output


@pytest.mark.asyncio
async def test_clone_tool_search_memory(tmp_paths):
    _seed_public_corpus(tmp_paths)
    names = {t["name"] for t in TOOLS}
    assert "search_memory" in names

    ctx = ToolContext(session_id="test-sess", ask_user=lambda q: "n")
    raw = await execute_tool(
        "search_memory",
        {"query": "plum-protocol", "kind": "sessions", "rebuild": True},
        ctx,
    )
    payload = json.loads(raw)
    assert "error" not in payload
    assert payload["hits"]
    assert payload["hits"][0]["kind"] == "sessions"

    bad = json.loads(await execute_tool("search_memory", {"query": ""}, ctx))
    assert bad["error_class"] == "invalid_query"
    assert bad["hits"] == []


def test_index_never_written_into_repo_tree(tmp_paths):
    _seed_public_corpus(tmp_paths)
    stats = rebuild_index()
    idx = Path(stats.index_path).resolve()
    assert idx.is_relative_to(PATHS.home.resolve())
    # tmp_paths dirs are siblings of home under the pytest tmp root; ensure we
    # did not drop an index into the redirected memory/ work tree either.
    assert not (PATHS.memory / INDEX_NAME).exists()
    assert idx.name == INDEX_NAME


def test_rebuild_flag_on_search_refreshes_docs(tmp_paths):
    _settings()
    (PATHS.memory / "identity.md").write_text(
        "# Identity\n\nFirst alpha-token pass.\n",
        encoding="utf-8",
    )
    search("alpha-token", rebuild=True)
    (PATHS.memory / "identity.md").write_text(
        "# Identity\n\nSecond beta-token pass.\n",
        encoding="utf-8",
    )
    # Without rebuild, stale index may still find alpha; with rebuild, beta wins.
    hits = search("beta-token", rebuild=True)
    assert hits
    assert search("alpha-token") == []


def test_concurrent_rebuild_index_is_race_free(tmp_paths):
    _seed_public_corpus(tmp_paths)
    errors: list[BaseException] = []
    barrier = threading.Barrier(4)

    def worker() -> None:
        barrier.wait(timeout=5)
        for _ in range(15):
            rebuild_index()

    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = [pool.submit(worker) for _ in range(4)]
        for fut in as_completed(futures):
            try:
                fut.result()
            except BaseException as exc:  # noqa: BLE001 — collect all failures
                errors.append(exc)

    assert errors == []
    stats = rebuild_index()
    assert stats.documents >= 1
    assert index_path().is_file()
    assert search("maple-notebook")
    assert search("cedar-bridge")


def test_sensitive_filename_leaves_zero_bytes_in_sqlite(tmp_paths):
    secret = "secretcorp"
    _settings(confidential_projects=[secret])
    (PATHS.memory / f"{secret}.md").write_text(
        "# Notes\n\nBenign body with only public-quartz words.\n",
        encoding="utf-8",
    )
    (PATHS.memory / "identity.md").write_text(
        "# Identity\n\nUses public-quartz tone.\n",
        encoding="utf-8",
    )
    rebuild_index()
    assert search(secret) == []
    assert search("public-quartz")
    raw = index_path().read_bytes()
    assert secret.encode("utf-8") not in raw
    assert secret.encode("utf-8").lower() not in raw.lower()


def test_symlinked_state_subdir_outside_home_is_skipped(isolated_home, tmp_path):
    """A top-level ``memory`` symlink that resolves outside home is refused."""
    _settings()
    outside = tmp_path / "outside-memory-tree"
    outside.mkdir()
    (outside / "leak.md").write_text(
        "# Leak\n\noutside-subdir-leak-token must stay out.\n",
        encoding="utf-8",
    )
    memory = PATHS.home / "memory"
    assert not memory.exists()
    memory.symlink_to(outside)
    assert PATHS.memory.resolve() == outside.resolve()
    assert not PATHS.memory.resolve().is_relative_to(PATHS.home.resolve())

    (PATHS.home / "work").mkdir(exist_ok=True)
    stats = rebuild_index()
    assert stats.by_kind.get("memory", 0) == 0
    assert search("outside-subdir-leak-token") == []
    if index_path().exists():
        assert b"outside-subdir-leak-token" not in index_path().read_bytes()


def test_home_path_with_uri_special_characters(tmp_path, monkeypatch):
    home = tmp_path / "home#frag?q=%20"
    home.mkdir()
    for name in ("memory", "work", "runs", "sessions", "projects", "logs"):
        (home / name).mkdir()
    monkeypatch.setenv("DELEGATA_HOME", str(home))
    PATHS.rebind()
    clear_cache()
    _settings()
    (PATHS.memory / "identity.md").write_text(
        "# Identity\n\nUses hash-home-token notes.\n",
        encoding="utf-8",
    )
    stats = rebuild_index()
    assert stats.documents >= 1
    hits = search("hash-home-token")
    assert hits
    assert index_path().is_relative_to(PATHS.home.resolve())


@pytest.mark.asyncio
async def test_clone_tool_search_memory_caps_limit_and_text(tmp_paths, monkeypatch):
    from delegata import clone_tools
    from delegata.memory_index import SearchHit

    long_title = "T" * (SEARCH_MEMORY_TEXT_MAX + 40)
    long_snip = "S" * (SEARCH_MEMORY_TEXT_MAX + 40)

    def fake_search(query, *, limit=20, kind=None, rebuild=False):
        assert limit == SEARCH_MEMORY_LIMIT_MAX
        return [
            SearchHit(
                kind="memory",
                path="memory/identity.md",
                title=long_title,
                snippet=long_snip,
                rank=-1.0,
            )
        ]

    monkeypatch.setattr(clone_tools, "search_memory_index", fake_search)
    ctx = ToolContext(session_id="cap-sess", ask_user=lambda q: "n")
    payload = json.loads(
        await execute_tool(
            "search_memory",
            {"query": "anything", "limit": 500},
            ctx,
        )
    )
    assert "error" not in payload
    assert payload["limit"] == SEARCH_MEMORY_LIMIT_MAX
    assert payload["truncated"] is True
    assert len(payload["hits"]) == 1
    hit = payload["hits"][0]
    assert len(hit["title"]) == SEARCH_MEMORY_TEXT_MAX
    assert hit["title"].endswith("…")
    assert len(hit["snippet"]) == SEARCH_MEMORY_TEXT_MAX
    assert hit["snippet"].endswith("…")
