import click

from delegata.approvals import default_cli_actor
from delegata.status import format_status_table
from delegata.tasks import (
    approve_task,
    capture_to_inbox,
    complete_task,
    list_work_tasks,
    reject_task,
    reopen_task,
    triage_inbox,
)


@click.command()
@click.argument("text", nargs=-1, required=True)
def capture(text):
    """Capture a thought into inbox"""
    combined = " ".join(text).strip()
    path = capture_to_inbox(combined)
    click.echo(f"Captured → {path}")


@click.command()
def triage():
    """Move inbox items to work/ with inferred type and agent"""
    n = triage_inbox()
    click.echo("Inbox empty." if n == 0 else f"Triaged {n} item(s).")


@click.command()
def status():
    """List active tasks"""
    click.echo(format_status_table(list_work_tasks()))


@click.command()
@click.argument("task_id")
def approve(task_id):
    """Approve ops or high-risk tasks before running"""
    task_file = approve_task(task_id, actor=default_cli_actor(), channel="cli")
    if not task_file:
        click.echo(f"Task not found: {task_id}", err=True)
        raise click.Abort()
    click.echo(
        f"Approved → {task_file.frontmatter.id} "
        f"(approval=auto, status={task_file.frontmatter.status})"
    )


@click.group()
def task():
    """Review workflow: complete, reject, or reopen tasks"""
    pass


@task.command()
@click.argument("task_id")
@click.option("--note", help="Reviewer note appended to task and run log")
def done(task_id, note):
    """Mark a task as done after review"""
    task_file = complete_task(task_id, note)
    if not task_file:
        click.echo(f"Task not found: {task_id}", err=True)
        raise click.Abort()
    click.echo(f"Done → {task_file.frontmatter.id}")


@task.command()
@click.argument("task_id")
@click.option("--reason", required=True, help="Why the output was rejected")
def reject(task_id, reason):
    """Reject a task's output (sets status: blocked)"""
    task_file = reject_task(task_id, reason, actor=default_cli_actor(), channel="cli")
    if not task_file:
        click.echo(f"Task not found: {task_id}", err=True)
        raise click.Abort()
    click.echo(f"Rejected → {task_file.frontmatter.id} (status=blocked)")


@task.command()
@click.argument("task_id")
def reopen(task_id):
    """Return a task to the queue if dependencies allow"""
    task_file, error = reopen_task(task_id)
    if not task_file:
        click.echo(f"Task not found: {task_id}", err=True)
        raise click.Abort()
    if error:
        click.echo(f"Cannot reopen: {error}", err=True)
        raise SystemExit(1)
    click.echo(f"Reopened → {task_file.frontmatter.id} (status=queued)")
