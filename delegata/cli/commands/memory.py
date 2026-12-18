"""CLI for local FTS5 memory search and reindex."""

from __future__ import annotations

import json

import click

from delegata.memory_index import (
    KINDS,
    InvalidQueryError,
    MemoryIndexError,
    rebuild_index,
    search,
)


@click.group()
def memory():
    """Search and reindex local memory, tasks, runs, and sessions"""


@memory.command(name="search")
@click.argument("query")
@click.option(
    "--rebuild",
    is_flag=True,
    help="Rebuild the FTS5 index before searching",
)
@click.option(
    "--limit",
    default=20,
    show_default=True,
    type=click.IntRange(1, 500),
    help="Max hits to return",
)
@click.option(
    "--kind",
    type=click.Choice(list(KINDS), case_sensitive=False),
    help="Restrict to one source kind",
)
@click.option("--json", "as_json", is_flag=True, help="Emit JSON")
def memory_search(query, rebuild, limit, kind, as_json):
    """Search memory/, work/, runs/, and session summaries (local FTS5)"""
    try:
        hits = search(query, limit=limit, kind=kind, rebuild=rebuild)
    except InvalidQueryError as exc:
        click.echo(f"Invalid query: {exc}", err=True)
        raise SystemExit(2) from exc
    except MemoryIndexError as exc:
        click.echo(f"Memory index error: {exc}", err=True)
        raise SystemExit(1) from exc

    if as_json:
        click.echo(
            json.dumps(
                {
                    "query": query,
                    "limit": limit,
                    "kind": kind,
                    "hits": [hit.to_dict() for hit in hits],
                },
                indent=2,
            )
        )
        return

    if not hits:
        click.echo("No matches.")
        return

    for hit in hits:
        rank = "" if hit.rank is None else f"  rank={hit.rank:.4f}"
        click.echo(f"[{hit.kind}] {hit.path}{rank}")
        click.echo(f"  {hit.title}")
        if hit.snippet:
            click.echo(f"  {hit.snippet}")
        click.echo("")


@memory.command(name="reindex")
@click.option("--json", "as_json", is_flag=True, help="Emit JSON")
def memory_reindex(as_json):
    """Rebuild the local FTS5 memory search index"""
    try:
        stats = rebuild_index()
    except MemoryIndexError as exc:
        click.echo(f"Memory index error: {exc}", err=True)
        raise SystemExit(1) from exc

    if as_json:
        click.echo(json.dumps(stats.to_dict(), indent=2))
        return

    click.echo(f"Indexed {stats.documents} document(s) → {stats.index_path}")
    for kind_name in KINDS:
        click.echo(f"  {kind_name:10s} {stats.by_kind.get(kind_name, 0)}")
