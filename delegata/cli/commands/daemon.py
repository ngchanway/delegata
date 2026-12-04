import asyncio

import click

from delegata.daemon import Daemon, parse_interval, pid_file_path, stop_daemon


@click.group()
def daemon():
    """Unattended queue processing (L3)"""
    pass


@daemon.command()
@click.option(
    "--interval",
    default="5m",
    show_default=True,
    help="Poll interval (e.g. 30s, 5m, 1h)",
)
@click.option(
    "--max-concurrent", default=1, show_default=True, help="Max tasks run per cycle"
)
@click.option(
    "--cycles",
    type=int,
    default=None,
    help="Stop after N cycles (default: run until stopped)",
)
def start(interval, max_concurrent, cycles):
    """Start the scheduler daemon (runs in the foreground)"""
    if pid_file_path().exists():
        click.echo(
            f"Daemon appears to be running already ({pid_file_path()}). "
            "Run `delegata daemon stop` first.",
            err=True,
        )
        raise SystemExit(1)

    try:
        seconds = parse_interval(interval)
    except ValueError as e:
        click.echo(f"Error: {e}", err=True)
        raise click.Abort()

    runner = Daemon(interval=seconds, max_concurrent=max_concurrent, max_cycles=cycles)
    asyncio.run(runner.run())


@daemon.command()
def stop():
    """Stop a running daemon"""
    pid = stop_daemon()
    if pid is None:
        click.echo("No running daemon found.")
        return
    click.echo(f"Sent stop signal to daemon (pid {pid}).")
