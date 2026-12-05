from collections.abc import Callable
from typing import TypedDict

import click

from delegata.engine_config import (
    get_cost_based_engine_order,
    load_engine_preference_config,
)
from delegata.engines.constants import ENGINES
from delegata.engines.models import active_models_for_engine
from delegata.engines.selector import (
    get_available_engines,
    is_claude_available,
    is_gemini_available,
    is_openai_available,
)


def _engine_model_summary(engine: str) -> str:
    """Human-readable active model list derived from the registry."""
    models = active_models_for_engine(engine)
    if not models:
        return "(none)"
    if engine == "claude":
        parts = []
        for alias in ("opus", "sonnet", "haiku"):
            spec = next((m for m in models if alias in m.aliases), None)
            if spec:
                # e.g. opus (5.5) from claude-opus-5-5
                suffix = spec.id.removeprefix("claude-").removeprefix(f"{alias}-")
                parts.append(f"{alias} ({suffix})")
        return ", ".join(parts) if parts else ", ".join(m.id for m in models)
    return ", ".join(m.id for m in models)


def _engine_cost_summary(engine: str) -> str:
    """Weighted 40/60 cost range across active models for an engine."""
    models = active_models_for_engine(engine)
    if not models:
        return "n/a"
    costs = sorted(0.4 * m.pricing_input + 0.6 * m.pricing_output for m in models)
    label = f"${costs[0]:.2f}–${costs[-1]:.2f} per 1M tokens"
    if engine == "gemini":
        label += " ⭐ Most cost-effective"
    return label


class EngineInfo(TypedDict):
    label: str
    setup_key: str
    available: Callable[[], bool]


ENGINE_INFO: dict[str, EngineInfo] = {
    "gemini": {
        "label": "gemini (Google Gemini API)",
        "setup_key": "GEMINI_API_KEY",
        "available": is_gemini_available,
    },
    "claude": {
        "label": "claude (Anthropic API / AWS Bedrock)",
        "setup_key": "ANTHROPIC_API_KEY",
        "available": is_claude_available,
    },
    "codex": {
        "label": "codex (OpenAI API)",
        "setup_key": "OPENAI_API_KEY",
        "available": is_openai_available,
    },
}


@click.group(invoke_without_command=True)
@click.pass_context
def engines(ctx):
    """List available AI engines and their status"""
    if ctx.invoked_subcommand is not None:
        return

    click.echo("AI Engines:\n")

    for name, info in ENGINE_INFO.items():
        available = info["available"]()
        status = "✓ Available" if available else "✗ Not configured"
        click.echo(f"  {info['label']}")
        click.echo(f"    Status: {status}")
        click.echo(f"    Models: {_engine_model_summary(name)}")
        click.echo(f"    Cost: {_engine_cost_summary(name)}")
        if not available:
            click.echo(
                f"    Setup: delegata config credentials set {info['setup_key']}"
            )
        click.echo()

    config_obj = load_engine_preference_config()
    available_engines = get_available_engines()

    click.echo("Current Preference:")
    click.echo(f"  Order: {' → '.join(config_obj.engine_preference)}")
    click.echo(f"  Source: {config_obj.source}")
    if config_obj.engine_exclude:
        click.echo(f"  Excluded: {', '.join(config_obj.engine_exclude)}")
    click.echo()

    if available_engines:
        click.echo("Tip: Configure engine preferences with:")
        click.echo("  delegata config engines --help")
    else:
        click.echo("⚠️  No AI engines configured. Set up at least one:")
        click.echo("  delegata config credentials set GEMINI_API_KEY")
        click.echo("  delegata config credentials set ANTHROPIC_API_KEY")


@engines.command(name="cost-analysis")
def cost_analysis():
    """Show cost comparison across all engines and models"""
    from delegata.engines.models import get_models_by_engine

    click.echo("Engine Cost Analysis (per 1M tokens, 40/60 input/output ratio):\n")

    for engine in ENGINES:
        models = get_models_by_engine(engine)
        if not models:
            continue

        click.echo(f"{engine.capitalize()}:")

        model_costs = []
        for model in models:
            cost = (0.4 * model.pricing_input) + (0.6 * model.pricing_output)
            model_costs.append((model.id, cost, model.retired))

        model_costs.sort(key=lambda x: x[1])

        active_costs = [c for _, c, retired in model_costs if not retired]
        min_cost = min(active_costs) if active_costs else None
        max_cost = max(active_costs) if active_costs else None

        for model_id, cost, retired in model_costs:
            marker = ""
            if retired:
                marker = " (retired)"
            elif min_cost is not None and cost == min_cost and len(active_costs) > 1:
                marker = " ⭐"
            elif max_cost is not None and cost == max_cost and len(active_costs) > 1:
                marker = " 💰"
            click.echo(f"  {model_id:30s} ${cost:6.2f}{marker}")

        click.echo()

    order = get_cost_based_engine_order()
    click.echo(f"Recommended cost-based order: {' → '.join(order)}")
