import click

from delegata.paths import PATHS
from delegata.policy import validate_policy_rules
from delegata.sandbox import validate_sandbox_policy


@click.group()
def policy():
    """Inspect and validate delegation policy rules"""
    pass


@policy.command()
def validate():
    """Validate policies/rules.yaml and policies/sandbox.yaml"""
    problems = validate_policy_rules()
    problems.extend(validate_sandbox_policy())

    if not problems:
        click.echo(f"✓ Policy rules valid: {PATHS.policies / 'rules.yaml'}")
        sandbox_path = PATHS.resolve_layered("policies", "sandbox.yaml")
        if sandbox_path.exists():
            click.echo(f"✓ Sandbox policy valid: {sandbox_path}")
        else:
            click.echo("✓ Sandbox policy: using built-in defaults (mode: none)")
        return

    click.echo("Policy validation failed:\n", err=True)
    for problem in problems:
        click.echo(f"  ✗ {problem}", err=True)
    raise SystemExit(1)
