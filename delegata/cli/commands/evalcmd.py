"""Eval, traces, and improve CLI."""

import click

from delegata.eval import promote_trace_to_golden, run_golden_suite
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


@eval.command(name="run")
@click.option("--suite", default="golden", show_default=True)
def eval_run(suite):
    """Run the golden eval suite (deterministic, no live API)"""
    if suite != "golden":
        click.echo(f"Unknown suite: {suite}", err=True)
        raise SystemExit(1)
    rows = run_golden_suite()
    if not rows:
        click.echo("No golden cases in evals/golden/.")
        return
    failed = [row for row in rows if not row["ok"]]
    for row in rows:
        mark = "OK" if row["ok"] else "FAIL"
        click.echo(
            f"  [{mark}] {row['id']} passed={row['passed']} class={row['error_class']}"
        )
    if failed:
        click.echo(f"\n{len(failed)} golden case(s) failed.", err=True)
        raise SystemExit(1)
    click.echo(f"\n{len(rows)} golden case(s) passed.")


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
