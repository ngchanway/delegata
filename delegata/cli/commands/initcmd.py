"""Create the personal data directory outside the repository."""

from pathlib import Path

import click

from delegata.home import config_source_label, init_home
from delegata.paths import home_resolution


@click.command("init")
@click.option(
    "--path",
    "home_path",
    type=click.Path(),
    help="Directory to create. Saved in the XDG config file.",
)
@click.option(
    "--force",
    is_flag=True,
    help="Overwrite scaffold files that already exist.",
)
def init_cmd(home_path: str | None, force: bool) -> None:
    """Create $DELEGATA_HOME and copy the shipped examples into it."""
    chosen = Path(home_path).expanduser() if home_path else None
    try:
        created = init_home(chosen, save_config=chosen is not None, force=force)
    except ValueError as exc:
        click.echo(f"Error: {exc}", err=True)
        raise SystemExit(1) from exc

    active, source = home_resolution()
    click.echo(f"Initialised {created}")
    click.echo(f"Active home ({config_source_label()}): {active}")
    if chosen is not None and source == "env" and active != created:
        click.echo(
            "DELEGATA_HOME is set, so it overrides the path saved in the config file."
        )
    elif chosen is not None:
        click.echo("Saved this path in the XDG config file.")
    click.echo("Personal files in that directory stay out of the repository.")
