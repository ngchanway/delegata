import asyncio

import click

from delegata.run import run_task


@click.command()
@click.option("--task", "task_id", help="Execute specific task ID")
@click.option("--dry-run", is_flag=True, help="Dry run — no agent invoked")
@click.option(
    "--force", is_flag=True, help="Re-run a task that is not queued (e.g. review)"
)
def run(task_id, dry_run, force):
    """Run next queued task (or a specific one)"""
    result = asyncio.run(run_task(task_id, dry_run, force=force))
    if result.status == "blocked":
        raise SystemExit(1)
    if result.status == "error":
        raise SystemExit(2)


@click.command()
@click.argument("goal", nargs=-1, required=True)
def plan(goal):
    """Decompose a high-level goal into sub-tasks"""
    from delegata.plan import run_planning

    combined_goal = " ".join(goal).strip()
    asyncio.run(run_planning(combined_goal))
