import getpass
import sys

import click

from delegata.agents import get_user_teams
from delegata.config import (
    KNOWN_KEYS,
    delete_credential,
    get_credential_info,
    is_keyring_available,
    list_credentials,
    set_credential,
)
from delegata.paths import PATHS

from .preference import engines_config

SOURCE_LABELS = {
    "keyring": "system keyring",
    "env_file": ".env file",
    "environment": "shell environment",
}

SOURCE_LABELS_SHORT = {
    "keyring": "keyring",
    "env_file": ".env",
    "environment": "env",
}


@click.group()
def config():
    """Manage delegata configuration"""
    pass


config.add_command(engines_config, name="engines")


@config.group()
def credentials():
    """Manage API key credentials"""
    pass


@credentials.command(name="set")
@click.argument("key")
@click.argument("value", required=False)
@click.option("--env-file", is_flag=True, help="Store in .env file instead of keyring")
def set_key(key, value, env_file):
    """Set an API key credential"""
    interactive = sys.stdin.isatty()

    if not value:
        if not interactive:
            env_path = PATHS.home / ".env"
            click.echo(
                f"Error: no interactive terminal to prompt for {key}.\n"
                f"  Pass the value: delegata config credentials set {key} <value>\n"
                f"  Or export it for this shell: export {key}=...\n"
                f"  Or put it in {env_path} (copy from .env.example).",
                err=True,
            )
            raise SystemExit(1)
        if key in KNOWN_KEYS:
            metadata = KNOWN_KEYS[key]
            click.echo(f"Setting {key} for {metadata['engine']}")
            if "url" in metadata:
                click.echo(f"Get your key from: {metadata['url']}")
        value = getpass.getpass(f"Enter {key}: ")
        if not value:
            click.echo("Error: No value provided", err=True)
            raise SystemExit(1)

    if key not in KNOWN_KEYS:
        click.echo(f"Warning: {key} is not a known API key name", err=True)
        if interactive:
            if not click.confirm("Continue anyway?"):
                raise SystemExit(1)
        else:
            click.echo("Error: unknown key; refusing non-interactive set.", err=True)
            raise SystemExit(1)

    use_keyring = not env_file
    if use_keyring and not is_keyring_available():
        click.echo("Warning: System keyring is not available, using .env file instead")
        use_keyring = False
    elif not env_file and is_keyring_available():
        if interactive:
            click.echo("\nWhere should this credential be stored?")
            click.echo(
                "  1. System keyring (recommended) - macOS Keychain, Windows Credential Manager"
            )
            click.echo("  2. .env file under $DELEGATA_HOME")
            choice = click.prompt("Choose", type=click.Choice(["1", "2"]), default="1")
            use_keyring = choice == "1"
        else:
            # Non-interactive: prefer keyring when available; --env-file forces .env.
            use_keyring = True

    success, error = set_credential(key, value, use_keyring=use_keyring)

    if not success:
        click.echo(f"Error: {error}", err=True)
        raise SystemExit(1)

    storage = "system keyring" if use_keyring else ".env file"
    click.echo(f"✓ {key} stored in {storage}")


@credentials.command(name="get")
@click.argument("key")
def get_key(key):
    """Show status of an API key"""
    info = get_credential_info(key)

    click.echo(f"Credential: {key}")

    if not info.is_set:
        click.echo("Status: ✗ Not set")
        if key in KNOWN_KEYS:
            metadata = KNOWN_KEYS[key]
            click.echo(f"Used by: {metadata['engine']}")
            if "url" in metadata:
                click.echo(f"Get your key from: {metadata['url']}")
        click.echo(f"\nSet it with: delegata config credentials set {key}")
        return

    click.echo(f"Status: ✓ Set ({SOURCE_LABELS[info.source]})")
    click.echo(f"Value: {info.partial_value}")

    if info.format_valid is False:
        click.echo("⚠️  Warning: Key format may be invalid")
        if key in KNOWN_KEYS and "prefix" in KNOWN_KEYS[key]:
            expected = KNOWN_KEYS[key]["prefix"]
            click.echo(f"   Expected to start with: {expected}")


@credentials.command(name="list")
def list_keys():
    """List all API key credentials"""
    creds = list_credentials()

    click.echo("API Key Configuration:\n")

    for key, info in creds.items():
        metadata = KNOWN_KEYS[key]
        engine_name = metadata["engine"]

        if info.is_set:
            status = f"✓ Set ({SOURCE_LABELS_SHORT[info.source]})"
            if info.format_valid is False:
                status += " ⚠️"
        else:
            status = (
                "✗ Not set (required)" if metadata.get("required") else "- Optional"
            )

        click.echo(f"  {key:30s} {status}")
        click.echo(f"    Used by: {engine_name}")

        if not info.is_set and "url" in metadata:
            click.echo(f"    Get your key: {metadata['url']}")

        click.echo()

    click.echo("Set a key with: delegata config credentials set <KEY_NAME>")
    click.echo("Check a key with: delegata config credentials get <KEY_NAME>")


@credentials.command(name="delete")
@click.argument("key")
@click.confirmation_option(prompt="Are you sure you want to delete this credential?")
def delete_key(key):
    """Delete an API key credential"""
    result = delete_credential(key)

    if not result["keyring"] and not result["env_file"]:
        click.echo(f"No credential found for {key}")
        return

    removed_from = []
    if result["keyring"]:
        removed_from.append("system keyring")
    if result["env_file"]:
        removed_from.append(".env file")

    click.echo(f"✓ Removed {key} from: {', '.join(removed_from)}")
    click.echo("\nNote: If you exported this in your shell, run:")
    click.echo(f"  unset {key}")


@credentials.command()
def validate():
    """Validate all configured API keys"""
    creds = list_credentials()

    click.echo("Validating API keys...\n")

    has_any = False
    all_valid = True

    for key, info in creds.items():
        if not info.is_set:
            continue

        has_any = True
        metadata = KNOWN_KEYS[key]
        engine_name = metadata["engine"]

        if info.format_valid is False:
            click.echo(f"✗ {key} ({engine_name}): Invalid format")
            if "prefix" in metadata:
                click.echo(f"  Expected to start with: {metadata['prefix']}")
            all_valid = False
        elif info.format_valid is True:
            click.echo(f"✓ {key} ({engine_name}): Format OK")
        else:
            click.echo(f"- {key} ({engine_name}): No format validation")

    if not has_any:
        click.echo("No API keys configured.")
        click.echo("\nSet a key with: delegata config credentials set <KEY_NAME>")
        return

    click.echo()
    if all_valid:
        click.echo("✓ All configured keys have valid format")
    else:
        click.echo("⚠️  Some keys have invalid format")
        click.echo("\nNote: Format validation is advisory only.")
        click.echo("Keys will be tested when you run a task using that engine.")


@config.command()
def teams():
    """List user's team memberships"""
    user_teams = get_user_teams()
    if not user_teams:
        click.echo("No team memberships configured.")
        click.echo("\nTo join teams, set DELEGATA_USER_TEAMS environment variable:")
        click.echo('  export DELEGATA_USER_TEAMS="example-org,security"')
        click.echo("\nTeam names are yours. They match the teams: list on an agent.")
        click.echo("  • example-org — sample overlay team")
        click.echo("  • security — security review")
        return

    click.echo(f"Your team memberships ({len(user_teams)}):")
    for team in user_teams:
        click.echo(f"  • {team}")

    click.echo("\nTo modify, update DELEGATA_USER_TEAMS env var:")
    click.echo(f'  export DELEGATA_USER_TEAMS="{",".join(user_teams)}"')
