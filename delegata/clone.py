"""Conversational clone: lead agent with a tool loop."""

import json
import os
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .agents import load_agent_profile
from .clone_tools import TOOLS, ToolContext, execute_tool
from .engines.models import calculate_cost
from .engines.selector import is_claude_available, is_gemini_available
from .engines.tool_loop import (
    CACHE_CONTROL_EPHEMERAL,
    SystemPrompt,
    with_prompt_caching,
)
from .memory import list_memory
from .paths import PATHS
from .skills import list_skills
from .tasks import list_work_tasks
from .traces import Span, append_span, new_session_id, new_span_id

MAX_TURNS = 25
DEFAULT_COST_CEILING = 2.0
CompleteFn = Callable[..., Awaitable[Any]]


@dataclass
class CloneSession:
    session_id: str
    messages: list[dict[str, Any]] = field(default_factory=list)
    cost_usd: float = 0.0
    turn_count: int = 0
    model: str = "composer-2"
    engine_name: str = "claude"
    last_turn_span_id: str | None = None


def sessions_dir() -> Path:
    PATHS.sessions.mkdir(parents=True, exist_ok=True)
    return PATHS.sessions


def session_path(session_id: str) -> Path:
    return sessions_dir() / f"{session_id}.md"


def save_session(session: CloneSession) -> Path:
    path = session_path(session.session_id)
    lines = [
        "---",
        f"session_id: {session.session_id}",
        f"engine: {session.engine_name}",
        f"model: {session.model}",
        f"cost_usd: {session.cost_usd:.4f}",
        f"turns: {session.turn_count}",
        "---",
        "",
        json.dumps(session.messages, indent=2, default=str),
        "",
    ]
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


def load_session(session_id: str) -> CloneSession:
    path = session_path(session_id)
    raw = path.read_text(encoding="utf-8")
    payload = raw
    if raw.startswith("---"):
        parts = raw.split("---", 2)
        payload = parts[2] if len(parts) >= 3 else raw
    messages = json.loads(payload.strip() or "[]")
    return CloneSession(session_id=session_id, messages=messages)


def latest_session_id() -> str | None:
    paths = sorted(sessions_dir().glob("*.md"), reverse=True)
    for path in paths:
        if path.name.startswith("."):
            continue
        return path.stem
    return None


def _clone_profile_bits() -> tuple[str, str]:
    try:
        profile = load_agent_profile("clone")
        return profile.preamble, profile.output_contract
    except FileNotFoundError:
        return (
            "You are the user's work clone. Plan, ask when policy requires it, "
            "and spawn specialists instead of doing deep work in this conversation.",
            "Be concise. Ask before local code or ops. Summarize worker results.",
        )


def build_stable_system_prompt() -> str:
    """Stable clone instructions (safe to prompt-cache across turns)."""
    preamble, contract = _clone_profile_bits()
    return f"""{preamble}

## Output contract
{contract}

## Effort scaling
- Simple fact or status: answer yourself, 0 workers.
- Comparison or research: 1–4 advisory workers.
- Implementation: spawn local code agents sequenced with depends_on; never 10 in parallel.
- Max 4 workers at once. Depth 1 — workers cannot spawn workers.

## Delegation quality
When calling spawn_subagent you MUST supply objective, output_format, boundaries, project, and acceptance (pass/fail list). Vague one-liners are invalid.

## Policy
Never bypass approval. If a tool returns needs_approval or blocked, call ask_user, then approve_task only if the human agrees.
Never send email/Slack. Drafts only.
"""


def build_dynamic_system_prompt() -> str:
    """Per-turn context (memory index, skills, queue) — kept outside the cache prefix."""
    memory_bits = "; ".join(
        f"{item['name']}: {item['description']}" for item in list_memory()
    )
    skill_bits = (
        ", ".join(
            f"{item['name']} ({item['description'][:60]})" for item in list_skills()
        )
        or "(none)"
    )
    tasks = list_work_tasks()
    queued = sum(1 for t in tasks if t.frontmatter.status == "queued")
    needs = sum(
        1
        for t in tasks
        if t.frontmatter.approval == "required" and t.frontmatter.status == "queued"
    )
    return f"""## Memory (load with read_memory if needed)
{memory_bits}

## Skills (load_skill to read the full playbook)
{skill_bits}

## Queue
{queued} queued, {needs} need approval.
"""


def build_system_prompt() -> str:
    """Full system prompt as a single string (Gemini and non-caching callers)."""
    return f"{build_stable_system_prompt().rstrip()}\n\n{build_dynamic_system_prompt()}"


def build_system_prompt_blocks() -> list[dict[str, Any]]:
    """Anthropic system blocks with ``cache_control`` on the stable prefix only."""
    return [
        {
            "type": "text",
            "text": build_stable_system_prompt().rstrip(),
            "cache_control": dict(CACHE_CONTROL_EPHEMERAL),
        },
        {
            "type": "text",
            "text": build_dynamic_system_prompt(),
        },
    ]


def system_prompt_for_engine(engine_name: str) -> SystemPrompt:
    """Claude gets cacheable blocks; other engines get a flattened string."""
    if engine_name == "claude":
        return build_system_prompt_blocks()
    return build_system_prompt()


def tools_for_engine(engine_name: str) -> list[dict[str, Any]]:
    """Claude tools carry ``cache_control`` on the last definition."""
    if engine_name == "claude":
        return with_prompt_caching(TOOLS)
    return TOOLS


def select_clone_backend():
    """Prefer Claude for tool use; fall back to Gemini."""
    from .engines.claude import ClaudeEngine
    from .engines.gemini import GeminiEngine

    if is_claude_available():
        return ClaudeEngine(), "claude"
    if is_gemini_available():
        return GeminiEngine(), "gemini"
    raise RuntimeError(
        "No tool-capable engine configured. Set ANTHROPIC_API_KEY or GEMINI_API_KEY."
    )


def cost_ceiling() -> float:
    raw = os.environ.get("DELEGATA_CLONE_COST_CEILING", str(DEFAULT_COST_CEILING))
    try:
        return float(raw)
    except ValueError:
        return DEFAULT_COST_CEILING


async def run_clone_turn(
    session: CloneSession,
    user_text: str,
    *,
    complete_fn: CompleteFn,
    ask_user,
    on_progress: Callable[[str], None] | None = None,
) -> str:
    """One user turn: tool loop until the model replies with text or caps hit."""
    from .engines.models import resolve_model_alias

    def progress(msg: str) -> None:
        if on_progress:
            on_progress(msg)

    turn_span = new_span_id()
    session.last_turn_span_id = turn_span
    session.messages.append({"role": "user", "content": user_text})
    ctx = ToolContext(
        session_id=session.session_id,
        ask_user=ask_user,
        allow_spawn=True,
        last_turn_span_id=turn_span,
    )
    # Stable + dynamic blocks are fixed for this user turn so Anthropic cache
    # hits remain possible across tool iterations (queue can still move mid-turn).
    system = system_prompt_for_engine(session.engine_name)
    tools = tools_for_engine(session.engine_name)
    final_text = ""
    started = datetime.now(tz=UTC)
    turn_tokens_in = 0
    turn_tokens_out = 0
    turn_cache_write = 0
    turn_cache_read = 0
    turn_cost = 0.0

    for _ in range(MAX_TURNS):
        session.turn_count += 1
        if session.cost_usd >= cost_ceiling():
            final_text = (
                f"Session cost ceiling reached (${session.cost_usd:.4f}). Stop here."
            )
            append_span(
                Span(
                    session_id=session.session_id,
                    span_id=new_span_id(),
                    parent_id=turn_span,
                    kind="clone_turn",
                    name="cost_ceiling",
                    status="error",
                    error_class="cost_overrun",
                    cost_usd=session.cost_usd,
                    detail=final_text,
                )
            )
            break

        turn = await complete_fn(
            model=session.model,
            system=system,
            messages=session.messages,
            tools=tools,
        )
        model_id = session.model
        spec = resolve_model_alias(session.model, engine=session.engine_name)
        if spec:
            model_id = spec.id
        cache_write = int(getattr(turn, "cache_creation_input_tokens", 0) or 0)
        cache_read = int(getattr(turn, "cache_read_input_tokens", 0) or 0)
        call_cost = calculate_cost(
            model_id,
            turn.tokens_input,
            turn.tokens_output,
            engine=session.engine_name,
            cache_creation_input_tokens=cache_write,
            cache_read_input_tokens=cache_read,
        )
        session.cost_usd += call_cost
        turn_cost += call_cost
        turn_tokens_in += int(turn.tokens_input or 0)
        turn_tokens_out += int(turn.tokens_output or 0)
        turn_cache_write += cache_write
        turn_cache_read += cache_read

        if turn.tool_calls:
            assistant_content = turn.raw_content or (
                [{"type": "text", "text": turn.text}] if turn.text else []
            ) + [
                {
                    "type": "tool_use",
                    "id": call.id,
                    "name": call.name,
                    "input": call.arguments,
                }
                for call in turn.tool_calls
                if not turn.raw_content
            ]
            session.messages.append({"role": "assistant", "content": assistant_content})
            tool_results = []
            for call in turn.tool_calls:
                progress(f"tool {call.name}...")
                result_text = await execute_tool(call.name, call.arguments, ctx)
                append_span(
                    Span(
                        session_id=session.session_id,
                        span_id=new_span_id(),
                        parent_id=turn_span,
                        kind="tool",
                        name=call.name,
                        status="ok",
                        tokens_input=turn.tokens_input,
                        tokens_output=turn.tokens_output,
                        cache_creation_input_tokens=cache_write,
                        cache_read_input_tokens=cache_read,
                        cost_usd=0.0,
                        detail=result_text[:500],
                        extra={
                            "engine": session.engine_name,
                            "model": model_id,
                        },
                    )
                )
                tool_results.append(
                    {
                        "type": "tool_result",
                        "tool_use_id": call.id,
                        "name": call.name,
                        "content": result_text,
                    }
                )
            session.messages.append({"role": "user", "content": tool_results})
            continue

        final_text = turn.text or ""
        session.messages.append(
            {
                "role": "assistant",
                "content": turn.raw_content or [{"type": "text", "text": final_text}],
            }
        )
        break
    else:
        final_text = "Turn cap reached (25). Stopping so we don't loop."

    duration_ms = int((datetime.now(tz=UTC) - started).total_seconds() * 1000)
    model_id = session.model
    spec = resolve_model_alias(session.model, engine=session.engine_name)
    if spec:
        model_id = spec.id
    append_span(
        Span(
            session_id=session.session_id,
            span_id=turn_span,
            kind="clone_turn",
            name="user_turn",
            status="ok",
            duration_ms=duration_ms,
            tokens_input=turn_tokens_in,
            tokens_output=turn_tokens_out,
            cache_creation_input_tokens=turn_cache_write,
            cache_read_input_tokens=turn_cache_read,
            cost_usd=turn_cost,
            detail=final_text[:500],
            extra={
                "engine": session.engine_name,
                "model": model_id,
                "session_cost_usd": session.cost_usd,
            },
        )
    )
    save_session(session)
    return final_text


def new_session(engine_name: str, model: str) -> CloneSession:
    return CloneSession(
        session_id=new_session_id(),
        engine_name=engine_name,
        model=model,
    )
