"""Eval, traces, and improve CLI."""

import json
from pathlib import Path
from typing import Any

import click

from delegata.eval import (
    DEFAULT_SUITE,
    GoldenCaseError,
    promote_trace_to_golden,
    run_golden_suite,
    summarize_rows,
)
from delegata.improve import draft_proposal
from delegata.traces import list_spans


@click.group()
def traces():
    """Inspect clone/subagent traces"""
    pass


@traces.command(name="list")
@click.option("--session", "session_id", help="Filter by session id")
@click.option("--status", "status_filter", help="ok or error")
@click.option("--limit", default=30, show_default=True)
def traces_list(session_id, status_filter, limit):
    """List spans, newest sessions first"""
    spans = list_spans(session_id=session_id, status=status_filter)
    if not spans:
        click.echo("No traces found.")
        return
    header = f"{'SESSION':28s} {'KIND':12s} {'NAME':20s} {'STATUS':7s} CLASS"
    click.echo(header)
    click.echo("-" * 90)
    for span in spans[:limit]:
        click.echo(
            f"{span.session_id[:28]:28s} {span.kind[:12]:12s} {span.name[:20]:20s} "
            f"{span.status:7s} {span.error_class or ''}"
        )
    if len(spans) > limit:
        click.echo(f"... and {len(spans) - limit} more")


@traces.command(name="show")
@click.argument("session_id")
def traces_show(session_id):
    """Show all spans for a session"""
    spans = list_spans(session_id=session_id)
    if not spans:
        click.echo(f"No traces for session {session_id}.")
        return
    for span in spans:
        click.echo(
            f"- {span.kind}/{span.name} [{span.status}] "
            f"{span.error_class or ''} {span.detail[:80]}"
        )


@click.group()
def eval():
    """Offline eval suite and golden-case promotion"""
    pass


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


@eval.command(name="run")
@click.option(
    "--suite",
    type=click.Choice(["regression", "capability", "golden"]),
    default=DEFAULT_SUITE,
    show_default=True,
    help="regression gates, capability is tracked only, golden runs both",
)
@click.option(
    "--json",
    "json_path",
    type=click.Path(dir_okay=False, path_type=Path),
    help="Write per-case results and the pass rate to this file",
)
def eval_run(suite, json_path):
    """Run the golden eval suite (offline replay, no live API)

    Exits 1 if any regression case fails, or a golden file is malformed.
    Capability cases are reported but never change the exit code.
    """
    try:
        rows = run_golden_suite(None if suite == "golden" else suite)
    except GoldenCaseError as exc:
        click.echo(f"Invalid golden case: {exc}", err=True)
        if json_path is not None:
            # Keep the failure reason in the CI artefact (uploaded with if: always()).
            _write_json(
                json_path,
                {"requested_suite": suite, "status": "invalid", "error": str(exc)},
            )
        raise SystemExit(1) from exc
    summary = summarize_rows(rows)
    if json_path is not None:
        _write_json(json_path, {"requested_suite": suite, **summary})
    if not rows:
        click.echo(f"No {suite} cases in evals/golden/.")
        return
    for row in rows:
        mark = "OK" if row["ok"] else "FAIL"
        click.echo(
            f"  [{mark}] {row['suite']}/{row['id']} passed={row['passed']} "
            f"class={row['error_class']}"
        )
    for name, counts in summary["suites"].items():
        if counts["total"]:
            click.echo(
                f"\n{name}: {counts['ok']}/{counts['total']} ok "
                f"(pass rate {counts['pass_rate']:.0%})"
            )
    failed_regression = summary["suites"]["regression"]["failed"]
    if failed_regression:
        click.echo(f"\n{failed_regression} regression case(s) failed.", err=True)
        raise SystemExit(1)
    click.echo("\nNo regression failures.")


@eval.command(name="promote")
@click.argument("trace_id")
def eval_promote(trace_id):
    """Copy a session into evals/golden/ as a regression stub"""
    path = promote_trace_to_golden(trace_id)
    click.echo(f"Promoted → {path}")


@click.command()
@click.option("--since", "since_days", default=7, show_default=True, type=int)
def improve(since_days):
    """Draft an improvement proposal from recent failing traces (does not apply it)"""
    path = draft_proposal(since_days=since_days)
    click.echo(f"Drafted → {path}")
