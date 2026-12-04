import click

from delegata.paths import PATHS
from delegata.policy import validate_policy_rules


@click.group()
def policy():
    """Inspect and validate delegation policy rules"""
    pass


@policy.command()
def validate():
    """Validate policies/rules.yaml against delegation policy invariants"""
    problems = validate_policy_rules()

    if not problems:
        click.echo(f"✓ Policy rules valid: {PATHS.policies / 'rules.yaml'}")
        return

    click.echo("Policy validation failed:\n", err=True)
    for problem in problems:
        click.echo(f"  ✗ {problem}", err=True)
    raise SystemExit(1)
