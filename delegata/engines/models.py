"""
Centralized model registry for all AI engines.

Single source of truth for model metadata, pricing, capabilities, and mappings.

## Adding a New Model

To add a new model (e.g., Claude Opus 5.6):

1. Add a ModelSpec to MODEL_REGISTRY (ahead of any retired predecessors):
   ```python
   ModelSpec(
       id="claude-opus-5-6",
       engine="claude",
       tier="flagship",
       aliases=["opus"],  # Primary alias for this tier
       pricing_input=4.0,
       pricing_output=20.0,
       bedrock_id="anthropic.claude-opus-5-6",
   )
   ```

2. If replacing the default for a tier, clear aliases on the old model and
   mark it retired=True so it is never selected again:
   ```python
   ModelSpec(..., aliases=[], retired=True, ...)
   ```

3. Run tests: `pytest tests/test_models.py -v`

That's it! The new model automatically appears in:
- Smart model selection (selector.py)
- Cost calculations (all engines)
- CLI output (delegata engines)
- Test coverage
"""

from dataclasses import dataclass
from typing import Literal

ModelTier = Literal["flagship", "balanced", "fast", "ultra-fast"]


@dataclass(frozen=True)
class ModelSpec:
    """Complete specification for an AI model."""

    # Identity
    id: str  # Full model ID (e.g., "claude-opus-5-5")
    engine: str  # Engine name: claude, gemini, codex
    tier: ModelTier  # Complexity tier for selection

    # Aliases
    aliases: list[str]  # Short names (e.g., ["opus"])

    # Pricing (USD per million tokens)
    pricing_input: float
    pricing_output: float

    # Capabilities
    max_tokens: int = 8192
    supports_streaming: bool = True

    # Provider-specific
    bedrock_id: str | None = None  # AWS Bedrock model ID (Claude only)

    # Retired models stay in the registry for cost of old run logs but are
    # never selected (aliases must be empty; selection helpers skip them).
    retired: bool = False

    def __hash__(self):
        """Make ModelSpec hashable for use in sets/dicts."""
        return hash(self.id)


# ============================================================
# Model Registry - Single Source of Truth
# ============================================================

MODEL_REGISTRY: list[ModelSpec] = [
    # ============================================================
    # Claude Models (Anthropic API + AWS Bedrock)
    # Prices: https://platform.claude.com/docs/en/about-claude/pricing
    # IDs: https://platform.claude.com/docs/en/about-claude/models/overview
    # Bedrock IDs may lag first-party API IDs; verify on AWS before use.
    # ============================================================
    # Opus (Flagship) - Best reasoning, highest cost
    ModelSpec(
        id="claude-opus-5-5",
        engine="claude",
        tier="flagship",
        aliases=["opus"],
        pricing_input=4.0,
        pricing_output=20.0,
        bedrock_id="anthropic.claude-opus-5-5",
    ),
    ModelSpec(
        id="claude-opus-4-8",
        engine="claude",
        tier="flagship",
        aliases=[],
        pricing_input=5.0,
        pricing_output=25.0,
        bedrock_id="us.anthropic.claude-opus-4-8",
        retired=True,
    ),
    ModelSpec(
        id="claude-opus-4-7",
        engine="claude",
        tier="flagship",
        aliases=[],
        pricing_input=5.0,
        pricing_output=25.0,
        bedrock_id="us.anthropic.claude-opus-4-7",
        retired=True,
    ),
    ModelSpec(
        id="claude-opus-4-6",
        engine="claude",
        tier="flagship",
        aliases=[],
        pricing_input=5.0,
        pricing_output=25.0,
        bedrock_id="us.anthropic.claude-opus-4-6",
        retired=True,
    ),
    # Sonnet (Balanced) - Good quality, moderate cost
    ModelSpec(
        id="claude-sonnet-5-5",
        engine="claude",
        tier="balanced",
        aliases=["sonnet", "composer-2"],
        pricing_input=2.0,
        pricing_output=10.0,
        bedrock_id="anthropic.claude-sonnet-5-5",
    ),
    ModelSpec(
        id="claude-sonnet-4-6",
        engine="claude",
        tier="balanced",
        aliases=[],
        pricing_input=3.0,
        pricing_output=15.0,
        bedrock_id="us.anthropic.claude-sonnet-4-6",
        retired=True,
    ),
    ModelSpec(
        id="claude-sonnet-4-5",
        engine="claude",
        tier="balanced",
        aliases=[],
        pricing_input=3.0,
        pricing_output=15.0,
        bedrock_id="anthropic.claude-3-5-sonnet-20241022-v2:0",
        retired=True,
    ),
    ModelSpec(
        id="claude-sonnet-4-0",
        engine="claude",
        tier="balanced",
        aliases=[],
        pricing_input=3.0,
        pricing_output=15.0,
        bedrock_id="us.anthropic.claude-sonnet-4-0",
        retired=True,
    ),
    ModelSpec(
        id="claude-3-7-sonnet-20250219",
        engine="claude",
        tier="balanced",
        aliases=[],
        pricing_input=3.0,
        pricing_output=15.0,
        bedrock_id="us.anthropic.claude-3-7-sonnet-20250219-v1:0",
        retired=True,
    ),
    ModelSpec(
        id="claude-3-5-sonnet-20241022",
        engine="claude",
        tier="balanced",
        aliases=[],
        pricing_input=3.0,
        pricing_output=15.0,
        bedrock_id="us.anthropic.claude-3-5-sonnet-20241022-v2:0",
        retired=True,
    ),
    ModelSpec(
        id="claude-sonnet-3-5",
        engine="claude",
        tier="balanced",
        aliases=[],
        pricing_input=3.0,
        pricing_output=15.0,
        bedrock_id="anthropic.claude-3-5-sonnet-20241022-v2:0",
        retired=True,
    ),
    # Haiku (Fast) - Fastest, lowest cost
    # Haiku 5.5 is $0.10/$0.50 for prompts up to 100k tokens (standard registry price).
    ModelSpec(
        id="claude-haiku-5-5",
        engine="claude",
        tier="fast",
        aliases=["haiku"],
        pricing_input=0.10,
        pricing_output=0.50,
        bedrock_id="anthropic.claude-haiku-5-5",
    ),
    ModelSpec(
        id="claude-haiku-4-5",
        engine="claude",
        tier="fast",
        aliases=[],
        pricing_input=1.0,
        pricing_output=5.0,
        bedrock_id="us.anthropic.claude-haiku-4-5",
        retired=True,
    ),
    ModelSpec(
        id="claude-haiku-4-0",
        engine="claude",
        tier="fast",
        aliases=[],
        pricing_input=1.0,
        pricing_output=5.0,
        bedrock_id="us.anthropic.claude-haiku-4-0",
        retired=True,
    ),
    ModelSpec(
        id="claude-3-5-haiku-20241022",
        engine="claude",
        tier="fast",
        aliases=[],
        pricing_input=1.0,
        pricing_output=5.0,
        bedrock_id="us.anthropic.claude-3-5-haiku-20241022-v1:0",
        retired=True,
    ),
    # ============================================================
    # Gemini Models (Google Gemini API)
    # Prices: https://ai.google.dev/gemini-api/docs/pricing
    # Models / deprecations: https://ai.google.dev/gemini-api/docs/models
    #   https://ai.google.dev/gemini-api/docs/deprecations
    # ============================================================
    ModelSpec(
        id="gemini-4-hydrogen",
        engine="gemini",
        tier="flagship",
        aliases=["opus"],
        pricing_input=1.50,
        pricing_output=7.50,
    ),
    # gemini-3.8-flash: promo $0.75/$3.75 through 31 Dec 2026, then $1.50/$7.50.
    # Store the standard (post-promo) price for cost estimates.
    ModelSpec(
        id="gemini-3.8-flash",
        engine="gemini",
        tier="balanced",
        aliases=["sonnet", "composer-2"],
        pricing_input=1.50,
        pricing_output=7.50,
    ),
    ModelSpec(
        id="gemini-3.5-flash-lite",
        engine="gemini",
        tier="fast",
        aliases=["haiku"],
        pricing_input=0.30,
        pricing_output=2.50,
    ),
    # Still available for ultra-fast tier selection; no short aliases.
    ModelSpec(
        id="gemini-3.1-flash-lite",
        engine="gemini",
        tier="ultra-fast",
        aliases=[],
        pricing_input=0.25,
        pricing_output=1.50,
    ),
    # Retired / routed predecessors (kept for costing old run logs).
    ModelSpec(
        id="gemini-2.5-pro",
        engine="gemini",
        tier="flagship",
        aliases=[],
        pricing_input=1.25,
        pricing_output=10.00,
        retired=True,
    ),
    ModelSpec(
        id="gemini-3.5-flash",
        engine="gemini",
        tier="balanced",
        aliases=[],
        # Endpoint routes to gemini-3.6-flash; use that family's standard rate.
        pricing_input=1.50,
        pricing_output=7.50,
        retired=True,
    ),
    ModelSpec(
        id="gemini-2.5-flash",
        engine="gemini",
        tier="fast",
        aliases=[],
        pricing_input=0.30,
        pricing_output=2.50,
        retired=True,
    ),
    # ============================================================
    # OpenAI Models (Codex)
    # Prices: https://developers.openai.com/api/docs/pricing
    # gpt-4 / gpt-4-turbo / gpt-3.5-turbo shut down 23 Oct 2026.
    # ============================================================
    ModelSpec(
        id="gpt-6.2-sol",
        engine="codex",
        tier="flagship",
        aliases=["opus"],
        pricing_input=2.0,
        pricing_output=10.0,
        max_tokens=8192,
    ),
    ModelSpec(
        id="gpt-6.1-terra",
        engine="codex",
        tier="balanced",
        aliases=["sonnet", "composer-2"],
        pricing_input=1.0,
        pricing_output=5.0,
        max_tokens=8192,
    ),
    ModelSpec(
        id="gpt-6-luna",
        engine="codex",
        tier="fast",
        aliases=["haiku"],
        pricing_input=0.10,
        pricing_output=0.50,
        max_tokens=8192,
    ),
    ModelSpec(
        id="gpt-4",
        engine="codex",
        tier="flagship",
        aliases=[],
        pricing_input=30.0,
        pricing_output=60.0,
        max_tokens=8192,
        retired=True,
    ),
    ModelSpec(
        id="gpt-4-turbo",
        engine="codex",
        tier="balanced",
        aliases=[],
        pricing_input=10.0,
        pricing_output=30.0,
        max_tokens=8192,
        retired=True,
    ),
    ModelSpec(
        id="gpt-3.5-turbo",
        engine="codex",
        tier="fast",
        aliases=[],
        pricing_input=0.50,
        pricing_output=1.50,
        max_tokens=4096,
        retired=True,
    ),
]


# ============================================================
# Registry Query Functions
# ============================================================


def get_model_for_tier(engine: str, tier: ModelTier) -> ModelSpec | None:
    """
    Get the default (non-retired) model for a given engine and complexity tier.

    Replaces: selector.py select_model_for_engine() if/elif chains

    Args:
        engine: Engine name (claude, gemini, codex)
        tier: Complexity tier (flagship, balanced, fast, ultra-fast)

    Returns:
        ModelSpec if found, None otherwise

    Examples:
        >>> get_model_for_tier("claude", "flagship")
        ModelSpec(id="claude-opus-5-5", ...)

        >>> get_model_for_tier("gemini", "balanced")
        ModelSpec(id="gemini-3.8-flash", ...)
    """
    for model in MODEL_REGISTRY:
        if model.retired:
            continue
        if model.engine == engine and model.tier == tier:
            return model
    return None


def resolve_model_alias(alias: str, engine: str | None = None) -> ModelSpec | None:
    """
    Resolve model alias or ID to full ModelSpec.

    Replaces: Individual engine MODEL_ALIASES dicts

    Args:
        alias: Model alias (e.g., "opus") or full ID (e.g., "claude-opus-5-5")
        engine: Optional engine filter to avoid cross-engine alias conflicts

    Returns:
        ModelSpec if found, None otherwise

    Notes:
        Exact ID matches still resolve retired models (for costing old logs).
        Alias matches never resolve retired models (aliases must be empty).

    Examples:
        >>> resolve_model_alias("opus", engine="claude")
        ModelSpec(id="claude-opus-5-5", ...)

        >>> resolve_model_alias("composer-2", engine="gemini")
        ModelSpec(id="gemini-3.8-flash", ...)

        >>> resolve_model_alias("claude-sonnet-5-5")
        ModelSpec(id="claude-sonnet-5-5", ...)
    """
    for model in MODEL_REGISTRY:
        # Filter by engine if specified
        if engine and model.engine != engine:
            continue

        # Check exact ID match (including retired, for cost of old runs)
        if alias == model.id:
            return model

        # Check alias match — retired models must not carry aliases
        if not model.retired and alias in model.aliases:
            return model

    return None


# Anthropic prompt-cache multipliers vs base input price (5-minute ephemeral).
# https://platform.claude.com/docs/en/about-claude/pricing
CACHE_CREATION_MULTIPLIER = 1.25
CACHE_READ_MULTIPLIER = 0.1


def calculate_cost(
    model_id: str,
    input_tokens: int,
    output_tokens: int,
    *,
    engine: str | None = None,
    cache_creation_input_tokens: int = 0,
    cache_read_input_tokens: int = 0,
) -> float:
    """
    Calculate cost in USD for any model.

    Replaces: Individual engine _calculate_cost() methods

    Args:
        model_id: Model ID or alias
        input_tokens: Uncached input tokens (Anthropic ``usage.input_tokens``;
            does not include cache write/read tokens)
        output_tokens: Number of output tokens
        engine: Optional engine filter so aliases like ``composer-2`` resolve
            to the engine that actually ran the call (avoids Claude pricing
            for a Gemini critic).
        cache_creation_input_tokens: Tokens written to a provider cache
            (billed at ``CACHE_CREATION_MULTIPLIER`` × input price)
        cache_read_input_tokens: Tokens served from a provider cache
            (billed at ``CACHE_READ_MULTIPLIER`` × input price)

    Returns:
        Cost in USD, rounded to 6 decimal places

    Notes:
        Cache token counts default to 0 so callers and old traces without
        those fields keep the previous input+output-only formula. Uncached
        input is never added to cache counts (no double-counting).

    Examples:
        >>> calculate_cost("claude-opus-5-5", 100_000, 50_000)
        1.4  # (100k/1M)*$4 + (50k/1M)*$20

        >>> calculate_cost("gemini-3.8-flash", 100_000, 50_000)
        0.525

        >>> calculate_cost("gemini-3.1-flash-lite", 100_000, 50_000, engine="gemini")
        0.1
    """
    uncached = max(0, int(input_tokens or 0))
    out = max(0, int(output_tokens or 0))
    cache_write = max(0, int(cache_creation_input_tokens or 0))
    cache_read = max(0, int(cache_read_input_tokens or 0))

    model = resolve_model_alias(model_id, engine=engine)
    if not model:
        # Fallback to moderate pricing if model not found
        input_price = 3.0
        output_price = 15.0
    else:
        input_price = model.pricing_input
        output_price = model.pricing_output

    input_cost = (uncached / 1_000_000) * input_price
    cache_write_cost = (
        (cache_write / 1_000_000) * input_price * CACHE_CREATION_MULTIPLIER
    )
    cache_read_cost = (cache_read / 1_000_000) * input_price * CACHE_READ_MULTIPLIER
    output_cost = (out / 1_000_000) * output_price
    return round(input_cost + cache_write_cost + cache_read_cost + output_cost, 6)


def get_models_by_engine(engine: str) -> list[ModelSpec]:
    """
    Get all models for a specific engine.

    Args:
        engine: Engine name (claude, gemini, codex)

    Returns:
        List of ModelSpec for that engine

    Example:
        >>> claude_models = get_models_by_engine("claude")
        >>> len(claude_models) >= 10
        True
    """
    return [m for m in MODEL_REGISTRY if m.engine == engine]


def get_all_engines() -> list[str]:
    """
    Get list of all engine names in registry.

    Returns:
        Sorted list of unique engine names

    Example:
        >>> get_all_engines()
        ['claude', 'codex', 'gemini']
    """
    return sorted(set(m.engine for m in MODEL_REGISTRY))


def get_cheapest_model(tier: ModelTier | None = None) -> ModelSpec | None:
    """
    Find cheapest non-retired model, optionally filtered by tier.

    Useful for cost optimization features.
    Uses weighted cost: 40% input + 60% output (typical agentic workload).

    Args:
        tier: Optional tier filter (flagship, balanced, fast, ultra-fast)

    Returns:
        ModelSpec of cheapest model, or None if no models match

    Examples:
        >>> cheapest = get_cheapest_model()
        >>> cheapest.id
        'claude-haiku-5-5'  # Lowest weighted 40/60 cost among non-retired models

        >>> cheapest_flagship = get_cheapest_model(tier="flagship")
        >>> cheapest_flagship.id
        'gemini-4-hydrogen'  # Cheapest flagship model
    """
    models = [m for m in MODEL_REGISTRY if not m.retired]
    if tier:
        models = [m for m in models if m.tier == tier]

    if not models:
        return None

    # Weighted cost calculation (40/60 split input/output)
    def weighted_cost(m: ModelSpec) -> float:
        return m.pricing_input * 0.4 + m.pricing_output * 0.6

    return min(models, key=weighted_cost)


def active_models_for_engine(engine: str) -> list[ModelSpec]:
    """Non-retired models for an engine, in registry order."""
    return [m for m in get_models_by_engine(engine) if not m.retired]
