from pathlib import Path

import click

from delegata.projects import load_project_registry, validate_project_registry


@click.group()
def projects():
    """Manage the project registry (projects/registry.yaml)"""
    pass


@projects.command(name="list")
def list_projects():
    """List registered projects"""
    registry = load_project_registry()
    if not registry:
        click.echo("No projects registered. Add them to projects/registry.yaml")
        return

    click.echo(f"Registered projects ({len(registry)}):\n")
    for name, entry in registry.items():
        entry = entry or {}
        repo = entry.get("repo", "(no repo)")
        exists = "✓" if repo and Path(repo).exists() else "✗"
        click.echo(f"  {name}")
        click.echo(f"    repo: {repo} {exists}")
        if entry.get("default_agent"):
            click.echo(f"    default_agent: {entry['default_agent']}")
        if entry.get("aliases"):
            click.echo(f"    aliases: {', '.join(entry['aliases'])}")
        click.echo()


@projects.command()
def validate():
    """Validate registry structure and repo paths"""
    problems = validate_project_registry()

    if not problems:
        count = len(load_project_registry())
        click.echo(f"✓ Registry valid ({count} project(s))")
        return

    click.echo("Registry validation failed:\n", err=True)
    for problem in problems:
        click.echo(f"  ✗ {problem}", err=True)
    raise SystemExit(1)
