"""Clone REPL: `delegata` / `delegata chat`."""

import asyncio

import click

from delegata.agents import load_agent_profile
from delegata.clone import (
    build_system_prompt,
    latest_session_id,
    load_session,
    new_session,
    run_clone_turn,
    select_clone_backend,
)
from delegata.clone_tools import ToolContext, execute_tool
from delegata.tasks import list_work_tasks


def _banner(engine_name: str, model: str) -> str:
    tasks = list_work_tasks()
    queued = sum(1 for t in tasks if t.frontmatter.status == "queued")
    needs = sum(
        1
        for t in tasks
        if t.frontmatter.approval == "required" and t.frontmatter.status == "queued"
    )
    return f"Clone · {engine_name} · {model} · {queued} queued · {needs} needs approval"


def _ask_user(question: str) -> str:
    click.echo(f"clone> {question}")
    try:
        return input("you> ").strip()
    except EOFError:
        return "n"


def _handle_slash(line: str, session) -> bool:
    """Return True if the REPL should exit."""
    parts = line.strip().split(maxsplit=1)
    cmd = parts[0].lower()
    rest = parts[1] if len(parts) > 1 else ""

    if cmd in ("/quit", "/exit"):
        return True
    if cmd == "/status":
        from delegata.status import format_status_table

        click.echo(format_status_table(list_work_tasks()))
        return False
    if cmd == "/approve":
        from delegata.tasks import approve_task

        task_id = rest.strip()
        if not task_id:
            click.echo("Usage: /approve <task-id>")
            return False
        task = approve_task(task_id)
        if not task:
            click.echo(f"Task not found: {task_id}")
        else:
            click.echo(f"Approved → {task.frontmatter.id}")
        return False
    if cmd in ("/good", "/bad"):
        ctx = ToolContext(
            session_id=session.session_id,
            ask_user=_ask_user,
            last_turn_span_id=session.last_turn_span_id,
        )
        reason = rest
        asyncio.run(
            execute_tool(
                "label_turn",
                {"verdict": cmd[1:], "reason": reason},
                ctx,
            )
        )
        click.echo(f"Labeled last turn {cmd[1:]}.")
        return False
    click.echo(f"Unknown command {cmd}. Try /status /approve /good /bad /quit")
    return False


@click.command()
@click.option("--resume", is_flag=True, help="Resume the latest session")
@click.option("--session", "session_id", help="Resume a specific session id")
def chat(resume, session_id):
    """Talk to the clone (default command when `delegata` has no subcommand)."""
    try:
        engine, engine_name = select_clone_backend()
    except RuntimeError as exc:
        click.echo(str(exc), err=True)
        raise SystemExit(1)

    model = "composer-2"
    try:
        profile = load_agent_profile("clone")
        model = profile.model or model
        engine_name_pref = profile.engine
        if engine_name_pref == engine_name:
            pass
    except FileNotFoundError:
        pass

    if session_id:
        session = load_session(session_id)
    elif resume:
        latest = latest_session_id()
        if not latest:
            click.echo("No previous session to resume.")
            raise SystemExit(1)
        session = load_session(latest)
    else:
        session = new_session(engine_name, model)
    session.engine_name = engine_name
    session.model = model

    click.echo(_banner(engine_name, model))
    click.echo("Type /quit to exit. /status /approve /good /bad also work.\n")

    async def complete_fn(**kwargs):
        return await engine.complete(**kwargs)

    def on_progress(msg: str) -> None:
        click.echo(f"  … {msg}", err=True)

    # Touch system prompt so missing clone profile fails loudly at start
    build_system_prompt()

    while True:
        try:
            line = input("you> ")
        except (EOFError, KeyboardInterrupt):
            click.echo("\nBye.")
            return
        if not line.strip():
            continue
        if line.startswith("/"):
            if _handle_slash(line, session):
                click.echo("Bye.")
                return
            continue

        try:
            reply = asyncio.run(
                run_clone_turn(
                    session,
                    line.strip(),
                    complete_fn=complete_fn,
                    ask_user=_ask_user,
                    on_progress=on_progress,
                )
            )
        except Exception as exc:
            click.echo(f"clone error: {exc}", err=True)
            continue
        click.echo(f"clone> {reply}")
