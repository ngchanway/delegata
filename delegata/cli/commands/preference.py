import click

from delegata.engine_config import (
    delete_engine_preference_config,
    get_cost_based_engine_order,
    get_engine_default_cost,
    load_engine_preference_config,
    save_engine_preference_config,
    validate_engine_list,
)
from delegata.engines.selector import get_available_engines


@click.group()
def engines_config():
    """Manage engine preference configuration"""
    pass


@engines_config.command(name="show")
def show_preference():
    """Show current engine preference configuration"""
    config_obj = load_engine_preference_config()
    available = get_available_engines()

    click.echo("Current Engine Preference Configuration:\n")
    click.echo(f"Source: {config_obj.source}")
    click.echo(f"Strategy: {config_obj.ordering_strategy}")
    if config_obj.ordering_strategy == "auto-cost":
        ratio = config_obj.cost_optimization.get("input_output_ratio", [40, 60])
        click.echo(f"  (cost-optimized, {ratio[0]}/{ratio[1]} input/output ratio)")
    click.echo()

    click.echo("Preference Order:")
    for i, engine in enumerate(config_obj.engine_preference, 1):
        status = "✓" if engine in available else "✗"
        excluded = " (excluded)" if engine in config_obj.engine_exclude else ""
        cost = get_engine_default_cost(engine)
        click.echo(f"  {i}. {engine:15s} {status}  ${cost:6.2f}/1M{excluded}")

    if config_obj.engine_exclude:
        click.echo(f"\nExcluded: {', '.join(config_obj.engine_exclude)}")


@engines_config.command(name="set")
@click.argument("order")
@click.option("--project", is_flag=True, help="Save to project config (.delegata/)")
@click.option("--user", is_flag=True, help="Save to user config (~/.delegata/)")
@click.option("--exclude", help="Comma-separated list of engines to exclude")
def set_preference(order, project, user, exclude):
    """
    Set engine preference order.

    ORDER can be:
      - "auto-cost" for cost-based ordering
      - Comma-separated engine list (e.g., "claude,gemini,codex")

    Examples:
      delegata config engines set auto-cost
      delegata config engines set "claude,gemini" --project
      delegata config engines set auto-cost --exclude codex --user
    """
    if order == "auto-cost":
        engine_list = get_cost_based_engine_order()
        strategy = "auto-cost"
    else:
        engine_list = [e.strip() for e in order.split(",")]
        strategy = "explicit"

    valid, error = validate_engine_list(engine_list)
    if not valid:
        click.echo(f"Error: {error}", err=True)
        raise click.Abort()

    exclude_list = []
    if exclude:
        exclude_list = [e.strip() for e in exclude.split(",")]
        valid, error = validate_engine_list(exclude_list)
        if not valid:
            click.echo(f"Error: {error}", err=True)
            raise click.Abort()

    config_data = {
        "engine_preference": engine_list,
        "engine_exclude": exclude_list,
        "ordering_strategy": strategy,
    }

    scope = "project" if project else "user"
    config_path = save_engine_preference_config(config_data, scope=scope)

    click.echo(f"✓ Engine preference set to: {', '.join(engine_list)}")
    if exclude_list:
        click.echo(f"  Excluding: {', '.join(exclude_list)}")
    click.echo(f"  Saved to: {config_path}")


@engines_config.command(name="reset")
@click.option("--project", is_flag=True, help="Remove project config")
@click.option("--user", is_flag=True, help="Remove user config")
def reset_preference(project, user):
    """Reset engine preferences to cost-based defaults"""
    removed = []

    if project or (not project and not user):
        removed_path = delete_engine_preference_config("project")
        if removed_path:
            removed.append(f"project ({removed_path})")

    if user or (not project and not user):
        removed_path = delete_engine_preference_config("user")
        if removed_path:
            removed.append(f"user ({removed_path})")

    if removed:
        click.echo("✓ Reset to cost-based defaults")
        click.echo(f"  Removed: {', '.join(removed)}")
    else:
        click.echo("No configuration files to remove.")

    config_obj = load_engine_preference_config()
    click.echo(f"\nNow using: {' → '.join(config_obj.engine_preference)} (cost-based)")
