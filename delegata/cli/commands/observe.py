import datetime
import json

import click

from delegata.approvals import (
    briefing_lines,
    format_decision_line,
    list_decisions,
)
from delegata.runlogs import list_run_logs
from delegata.status import summarize_by_status
from delegata.tasks import list_work_tasks


def _created_within_days(created: str, days: int) -> bool:
    try:
        created_dt = datetime.datetime.fromisoformat(created)
    except (ValueError, TypeError):
        return False
    if created_dt.tzinfo is None:
        created_dt = created_dt.replace(tzinfo=datetime.UTC)
    cutoff = datetime.datetime.now(tz=datetime.UTC) - datetime.timedelta(days=days)
    return created_dt >= cutoff


@click.command()
def stats():
    """Tasks by status, cost, success rate, and durations"""
    tasks = list_work_tasks()
    logs = list_run_logs()

    click.echo("Tasks by status:")
    counts = summarize_by_status(tasks)
    if not counts:
        click.echo("  (no tasks)")
    for status_name, count in sorted(counts.items()):
        click.echo(f"  {status_name:10s} {count}")

    click.echo(f"\nRuns: {len(logs)} total")
    if logs:
        completed = [log for log in logs if log.status == "completed"]
        click.echo(f"  Success rate: {len(completed) / len(logs) * 100:.0f}%")

        durations = [log.duration_ms for log in logs if log.duration_ms]
        if durations:
            click.echo(
                f"  Mean duration: {sum(durations) / len(durations) / 1000:.1f}s"
            )

        for days in (7, 30):
            window = [log for log in logs if _created_within_days(log.created, days)]
            cost = sum(log.cost_usd for log in window)
            click.echo(f"  Cost last {days} days: ${cost:.4f} ({len(window)} runs)")

        total_cost = sum(log.cost_usd for log in logs)
        total_tokens = sum(log.tokens_total for log in logs)
        click.echo(f"  All-time: ${total_cost:.4f}, {total_tokens:,} tokens")


@click.group()
def runs():
    """Inspect run logs"""
    pass


@runs.command(name="list")
@click.option("--task", "task_id", help="Filter by task ID")
@click.option("--status", "status_filter", help="Filter by run status (e.g. error)")
@click.option("--limit", default=20, show_default=True, help="Max rows")
def list_runs(task_id, status_filter, limit):
    """List run logs, newest first"""
    logs = list_run_logs(task_id=task_id, status=status_filter)
    if not logs:
        click.echo("No run logs found.")
        return

    header = f"{'TASK':36s} {'STATUS':10s} {'ENGINE':10s} {'COST':>8s}  LOG"
    click.echo(header)
    click.echo("-" * (len(header) + 20))
    for log in logs[:limit]:
        click.echo(
            f"{log.task_id[:36]:36s} {log.status:10s} {log.engine:10s} "
            f"${log.cost_usd:7.4f}  {log.path.name}"
        )
    if len(logs) > limit:
        click.echo(f"... and {len(logs) - limit} more (use --limit)")


@click.command()
def briefing():
    """Morning briefing: queue, blockers, approvals, yesterday's cost"""
    tasks = list_work_tasks()
    counts = summarize_by_status(tasks)

    queued = counts.get("queued", 0)
    blocked = [t for t in tasks if t.frontmatter.status == "blocked"]
    review = [t for t in tasks if t.frontmatter.status == "review"]
    needs_approval = [
        t
        for t in tasks
        if t.frontmatter.approval == "required" and t.frontmatter.status == "queued"
    ]

    yesterday_logs = [
        log for log in list_run_logs() if _created_within_days(log.created, 1)
    ]
    yesterday_cost = sum(log.cost_usd for log in yesterday_logs)

    click.echo(f"Good morning. {len(tasks)} task(s) in work/.\n")
    click.echo(f"  Queued:          {queued}")
    click.echo(f"  In review:       {len(review)}")
    click.echo(f"  Blocked:         {len(blocked)}")
    click.echo(f"  Need approval:   {len(needs_approval)}")
    click.echo(f"  Cost last 24h:   ${yesterday_cost:.4f} ({len(yesterday_logs)} runs)")

    from delegata.traces import list_spans, pass_rate, summarize_failures

    spans = list_spans()
    rate = pass_rate(spans)
    if rate is not None:
        click.echo(f"  Eval pass rate:  {rate * 100:.0f}%")
    modes = summarize_failures(spans)
    if modes:
        top = ", ".join(
            f"{k}={v}" for k, v in sorted(modes.items(), key=lambda kv: -kv[1])[:5]
        )
        click.echo(f"  Failure modes:   {top}")

    rejects = sum(
        1
        for t in tasks
        if t.frontmatter.status == "blocked"
        and str(t.frontmatter.last_error or "").startswith("Rejected:")
    )
    if rejects:
        click.echo(f"  User rejects:    {rejects}")

    from delegata.notify import failure_line

    alert_problem = failure_line()
    if alert_problem:
        click.echo(f"  {alert_problem}")

    for line in briefing_lines(limit=5):
        if line.startswith("Recent"):
            click.echo(f"\n{line}")
        else:
            click.echo(line)

    if needs_approval:
        click.echo("\nAwaiting approval:")
        for t in needs_approval[:10]:
            click.echo(f"  • {t.frontmatter.id} — {t.frontmatter.title[:60]}")

    if blocked:
        click.echo("\nBlocked:")
        for t in blocked[:10]:
            # Full last_error: morning briefing lists at most 10 blockers and the
            # reason is the useful part; hard-truncating at 70 cut off real text.
            reason = t.frontmatter.last_error or "(no reason recorded)"
            click.echo(f"  • {t.frontmatter.id} — {reason}")

    if review:
        click.echo("\nReady for review:")
        for t in review[:10]:
            click.echo(f"  • {t.frontmatter.id} — {t.frontmatter.title[:60]}")


@click.command("audit")
@click.option("--task-id", "task_id", default=None, help="Filter by task id")
@click.option(
    "--limit", default=20, show_default=True, type=int, help="Max rows (newest first)"
)
@click.option("--json", "as_json", is_flag=True, help="Emit JSON array")
def audit(task_id: str | None, limit: int, as_json: bool) -> None:
    """List approval and rejection decisions (append-only audit trail)"""
    cap = max(limit, 0)
    # Fetch one extra row so we can hint when more exist without a second full read.
    entries = list_decisions(limit=cap + 1, task_id=task_id)
    truncated = len(entries) > cap
    if truncated:
        entries = entries[:cap]
    if as_json:
        click.echo(json.dumps([entry.to_dict() for entry in entries], indent=2))
        return
    if not entries:
        click.echo("No approval decisions recorded.")
        return
    for entry in entries:
        click.echo(format_decision_line(entry))
    if truncated:
        click.echo(f"... and more (showing {cap}; raise --limit)")
