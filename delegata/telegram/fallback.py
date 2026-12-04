"""Optional model fallback. Normal commands never reach this module."""

from __future__ import annotations

import json
import re

from ..types import AgentProfile, TaskFile, TaskFrontmatter
from .log import log_event
from .parse import Intent

_KINDS = {"new", "list", "briefing", "approve", "reject", "retry", "help", "show"}
_OBJECT = re.compile(r"\{.*\}", re.DOTALL)

# Prefer the cheaper configured engine for a short classification.
_ENGINE_ORDER = ("gemini", "codex", "claude")


def fallback_prompt(text: str) -> str:
    clipped = text.strip()[:2000]
    return (
        "You classify a message for a personal task bot. "
        "Reply with one JSON object and no other text. "
        "Keys: kind (one of new, list, briefing, approve, reject, retry, help), "
        "text (the task wording when kind is new, otherwise empty), "
        "task_id (only if the user wrote an id, otherwise empty), "
        "reason (only for reject, otherwise empty). "
        "Do not invent a task id. Do not approve anything yourself.\n\n"
        f"Message:\n{clipped}"
    )


def intent_from_model(raw: str) -> Intent | None:
    """Parse a model classification. The model cannot set confirm."""
    if not raw:
        return None
    match = _OBJECT.search(raw)
    if not match:
        return None
    try:
        data = json.loads(match.group(0))
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict):
        return None
    kind = str(data.get("kind") or "")
    if kind not in _KINDS:
        return None
    return Intent(
        kind=kind,
        text=str(data.get("text") or ""),
        task_id=str(data.get("task_id") or ""),
        reason=str(data.get("reason") or ""),
        confirm=False,
    )


def _cheap_model(engine_name: str) -> str:
    from ..engines.models import get_model_for_tier

    for tier in ("ultra-fast", "fast"):
        spec = get_model_for_tier(engine_name, tier)  # type: ignore[arg-type]
        if spec is not None:
            return spec.id
    return "default"


async def classify_message(text: str) -> str | None:
    """Classify with the cheapest configured engine. None when no engine is set."""
    from ..engines.index import get_engine
    from ..engines.selector import get_available_engines

    available = get_available_engines()
    if not available:
        return None
    engine_name = next(
        (name for name in _ENGINE_ORDER if name in available), available[0]
    )
    model = _cheap_model(engine_name)
    profile = AgentProfile(
        name="telegram-fallback",
        role="classifier",
        when_to_use="",
        preamble="Reply with JSON only.",
        runtime="advisory",
        model=model,
        engine=engine_name,
        output_contract="JSON",
        raw="",
    )
    frontmatter = TaskFrontmatter(
        id="telegram-fallback",
        title="classify",
        type="knowledge",
        status="queued",
        priority="low",
        agent="telegram-fallback",
        approval="auto",
        created="1970-01-01",
    )
    task = TaskFile(path="", frontmatter=frontmatter, body=text)
    prompt = fallback_prompt(text)
    try:
        result = await get_engine(engine_name).run(task, profile, prompt)
    except Exception as exc:
        log_event(f"fallback error {type(exc).__name__}")
        return None
    log_event(
        "fallback "
        f"engine={engine_name} "
        f"tokens_total={result.get('tokens_total', 0)} "
        f"cost_usd={float(result.get('cost_usd', 0.0)):.6f}"
    )
    if result.get("status") != "completed":
        return None
    summary = result.get("summary") or ""
    return str(summary) or None
