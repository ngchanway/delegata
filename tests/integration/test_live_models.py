"""Gated live smoke tests against real provider APIs.

Skipped unless DELEGATA_LIVE_MODEL_SMOKE=1 and the relevant API key is set.
Normal pytest / CI never exercise these calls.
"""

from __future__ import annotations

import os

import pytest
from delegata.engines.models import MODEL_REGISTRY, active_models_for_engine

LIVE_OPT_IN = os.environ.get("DELEGATA_LIVE_MODEL_SMOKE") == "1"


def _aliased_model_ids(engine: str) -> list[str]:
    """Unique non-retired model IDs that carry at least one alias."""
    ids: list[str] = []
    for model in active_models_for_engine(engine):
        if model.aliases and model.id not in ids:
            ids.append(model.id)
    return ids


def _require_live(env_key: str) -> None:
    if not LIVE_OPT_IN:
        pytest.skip("Set DELEGATA_LIVE_MODEL_SMOKE=1 to run live model smoke tests")
    if not os.environ.get(env_key):
        pytest.skip(f"{env_key} not set; skipping live smoke for this engine")


@pytest.mark.live
@pytest.mark.asyncio
@pytest.mark.parametrize("model_id", _aliased_model_ids("claude"))
async def test_live_claude_aliased_models(model_id: str):
    _require_live("ANTHROPIC_API_KEY")
    from anthropic import Anthropic

    client = Anthropic(api_key=os.environ["ANTHROPIC_API_KEY"], timeout=60)
    response = client.messages.create(
        model=model_id,
        max_tokens=8,
        messages=[{"role": "user", "content": "Reply with the single word: ok"}],
    )
    assert response.content
    text = "".join(getattr(b, "text", "") or "" for b in response.content)
    assert text.strip()


@pytest.mark.live
@pytest.mark.asyncio
@pytest.mark.parametrize("model_id", _aliased_model_ids("gemini"))
async def test_live_gemini_aliased_models(model_id: str):
    key = os.environ.get("GEMINI_API_KEY") or os.environ.get("ANTIGRAVITY_API_KEY")
    if not LIVE_OPT_IN:
        pytest.skip("Set DELEGATA_LIVE_MODEL_SMOKE=1 to run live model smoke tests")
    if not key:
        pytest.skip("GEMINI_API_KEY not set; skipping live smoke for Gemini")

    from google import genai
    from google.genai import types

    client = genai.Client(api_key=key)
    response = client.models.generate_content(
        model=model_id,
        contents="Reply with the single word: ok",
        config=types.GenerateContentConfig(max_output_tokens=8, temperature=0),
    )
    assert (response.text or "").strip()


@pytest.mark.live
@pytest.mark.asyncio
@pytest.mark.parametrize("model_id", _aliased_model_ids("codex"))
async def test_live_codex_aliased_models(model_id: str):
    _require_live("OPENAI_API_KEY")
    from openai import OpenAI

    client = OpenAI(api_key=os.environ["OPENAI_API_KEY"], timeout=60)
    response = client.chat.completions.create(
        model=model_id,
        messages=[{"role": "user", "content": "Reply with the single word: ok"}],
        max_tokens=8,
        temperature=0,
    )
    assert response.choices
    assert (response.choices[0].message.content or "").strip()


def _bedrock_ready() -> bool:
    if os.environ.get("CLAUDE_CODE_USE_BEDROCK") != "1":
        return False
    return bool(
        os.environ.get("AWS_BEARER_TOKEN_BEDROCK")
        or os.environ.get("AWS_ACCESS_KEY_ID")
        or os.environ.get("AWS_PROFILE")
    )


@pytest.mark.live
@pytest.mark.asyncio
async def test_live_claude_bedrock_default_if_configured():
    """Optional Bedrock path: only when Bedrock mode + creds are present."""
    if not LIVE_OPT_IN:
        pytest.skip("Set DELEGATA_LIVE_MODEL_SMOKE=1 to run live model smoke tests")
    if not _bedrock_ready():
        pytest.skip("Bedrock credentials / CLAUDE_CODE_USE_BEDROCK not configured")

    from anthropic import AnthropicBedrock
    from delegata.engines.models import get_model_for_tier

    spec = get_model_for_tier("claude", "balanced")
    assert spec is not None and spec.bedrock_id
    client = AnthropicBedrock(
        aws_region=os.environ.get("AWS_REGION", "us-west-2"),
        timeout=60,
    )
    response = client.messages.create(
        model=spec.bedrock_id,
        max_tokens=8,
        messages=[{"role": "user", "content": "Reply with the single word: ok"}],
    )
    assert response.content


def test_aliased_models_exist_in_registry():
    """Sanity: smoke targets are present even when live tests are skipped."""
    for engine in ("claude", "gemini", "codex"):
        ids = _aliased_model_ids(engine)
        assert ids, f"no aliased models for {engine}"
        for model_id in ids:
            assert any(m.id == model_id for m in MODEL_REGISTRY)
