import click

from delegata.agents import get_user_teams, list_available_agents, load_agent_profile


@click.command()
def agents():
    """List all agents accessible to current user"""
    user_teams = get_user_teams()
    agent_names = list_available_agents(user_teams)

    if not agent_names:
        click.echo("No agents available.")
        if not user_teams:
            click.echo(
                "\nTip: Set DELEGATA_USER_TEAMS env var to access team-specific agents."
            )
            click.echo('Example: export DELEGATA_USER_TEAMS="example-org,security"')
        return

    click.echo(f"Available agents ({len(agent_names)}):")
    if user_teams:
        click.echo(f"Your teams: {', '.join(user_teams)}\n")
    else:
        click.echo("Your teams: (none) - showing public agents only\n")

    # Group by visibility
    public_agents = []
    team_agents = []

    for name in agent_names:
        try:
            profile = load_agent_profile(name)
            if profile.visibility == "team":
                team_agents.append(profile)
            else:
                public_agents.append(profile)
        except Exception as e:
            click.echo(f"  • {name} (error loading: {e})")

    if team_agents:
        click.echo("Team Agents:")
        for profile in team_agents:
            teams_str = f"[{', '.join(profile.teams)}]"
            tags_str = f" #{', #'.join(profile.tags)}" if profile.tags else ""
            click.echo(f"  • {profile.name} {teams_str}{tags_str}")
        click.echo()

    if public_agents:
        click.echo("Public Agents:")
        for profile in public_agents:
            tags_str = f" #{', #'.join(profile.tags)}" if profile.tags else ""
            click.echo(f"  • {profile.name}{tags_str}")
