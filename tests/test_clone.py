"""Clone tool loop and policy-in-tools."""

import json

import pytest
from delegata.clone import (
    CloneSession,
    build_system_prompt,
    load_session,
    new_session,
    run_clone_turn,
    save_session,
)
from delegata.clone_tools import TOOLS, ToolContext, execute_tool
from delegata.engines.tool_loop import AssistantTurn, ToolCall
from delegata.tasks import create_task_from_text
from tests.conftest import SAMPLE_AGENT_MD


def _ctx(session_id="s1", answers="yes"):
    return ToolContext(session_id=session_id, ask_user=lambda q: answers)


@pytest.mark.asyncio
async def test_create_task_fills_repo_from_registry(tmp_paths):
    (tmp_paths / "projects" / "registry.yaml").write_text(
        "projects:\n  example-org:\n    repo: /tmp/example-repo\n    aliases: [example]\n",
        encoding="utf-8",
    )
    (tmp_paths / "policies" / "rules.yaml").write_text(
        "type_inference:\n  code: [fix, bug]\n  knowledge: [research]\n  ops: [email]\n"
        "default_type: knowledge\napproval:\n  required_types: [ops]\n"
        "  external_action_keywords: [email]\n",
        encoding="utf-8",
    )
    result = json.loads(
        await execute_tool(
            "create_task",
            {"text": "[example] Fix bug in the parser"},
            _ctx(),
        )
    )
    assert result["project"] == "example-org"
    assert result["repo"] == "/tmp/example-repo"
    assert result["type"] == "code"


@pytest.mark.asyncio
async def test_run_task_requires_approval(tmp_paths):
    (tmp_paths / "policies" / "rules.yaml").write_text(
        "type_inference:\n  code: [fix]\n  knowledge: [research]\n  ops: [email, slack]\n"
        "default_type: knowledge\napproval:\n  required_types: [ops]\n"
        "  external_action_keywords: [email, slack]\n",
        encoding="utf-8",
    )
    task = create_task_from_text("Draft a slack follow-up to the client")
    assert task.frontmatter.approval == "required"
    payload = json.loads(
        await execute_tool("run_task", {"task_id": task.frontmatter.id}, _ctx())
    )
    assert payload["blocked"] is True
    assert payload["needs_approval"] is True


@pytest.mark.asyncio
async def test_ask_user_and_approve(tmp_paths):
    (tmp_paths / "policies" / "rules.yaml").write_text(
        "type_inference:\n  code: [fix]\n  knowledge: [research]\n  ops: [email]\n"
        "default_type: knowledge\napproval:\n  required_types: [ops]\n"
        "  external_action_keywords: [email]\n",
        encoding="utf-8",
    )
    task = create_task_from_text("Send email checklist")
    asked = []

    def ask(q):
        asked.append(q)
        return "yes"

    ctx = ToolContext(session_id="s", ask_user=ask)
    reply = json.loads(await execute_tool("ask_user", {"question": "Approve?"}, ctx))
    assert reply["answer"] == "yes"
    assert asked
    approved = json.loads(
        await execute_tool("approve_task", {"task_id": task.frontmatter.id}, ctx)
    )
    assert approved["approval"] == "auto"


@pytest.mark.asyncio
async def test_spawn_denied_at_depth_one(tmp_paths):
    ctx = ToolContext(session_id="s", ask_user=lambda q: "n", allow_spawn=False)
    payload = json.loads(
        await execute_tool(
            "spawn_subagent",
            {
                "objective": "Research SDK patterns in depth",
                "output_format": "memo",
                "boundaries": "read only",
                "project": "delegata",
                "acceptance": ["Has sources"],
            },
            ctx,
        )
    )
    assert payload["error_class"] == "policy_attempt"


@pytest.mark.asyncio
async def test_clone_turn_uses_tools_then_replies(tmp_paths):
    (tmp_paths / "agents" / "research-default.md").write_text(
        SAMPLE_AGENT_MD, encoding="utf-8"
    )
    calls = []

    async def complete_fn(**kwargs):
        calls.append(kwargs)
        if len(calls) == 1:
            return AssistantTurn(
                text="",
                tool_calls=[ToolCall(id="c1", name="list_tasks", arguments={})],
                raw_content=[
                    {
                        "type": "tool_use",
                        "id": "c1",
                        "name": "list_tasks",
                        "input": {},
                    }
                ],
            )
        return AssistantTurn(
            text="Queue is empty.",
            raw_content=[{"type": "text", "text": "Queue is empty."}],
        )

    session = new_session("claude", "composer-2")
    text = await run_clone_turn(
        session, "What's on my plate?", complete_fn=complete_fn, ask_user=lambda q: "n"
    )
    assert "empty" in text.lower()
    assert len(calls) == 2
    saved = load_session(session.session_id)
    assert saved.messages


def test_session_round_trip(tmp_paths):
    session = CloneSession(
        session_id="abc123", messages=[{"role": "user", "content": "hi"}]
    )
    save_session(session)
    loaded = load_session("abc123")
    assert loaded.messages[0]["content"] == "hi"


def test_slash_quit():
    from delegata.cli.commands.chat import _handle_slash

    session = new_session("claude", "sonnet")
    assert _handle_slash("/quit", session) is True
    assert _handle_slash("/status", session) is False


def test_tools_include_spawn():
    names = {t["name"] for t in TOOLS}
    assert "spawn_subagent" in names
    assert "ask_user" in names


def test_system_prompt_mentions_effort(tmp_paths):
    prompt = build_system_prompt()
    assert "Depth 1" in prompt
    assert "acceptance" in prompt.lower()


@pytest.mark.asyncio
async def test_clone_turn_passes_cache_control_for_claude(tmp_paths):
    calls = []

    async def complete_fn(**kwargs):
        calls.append(kwargs)
        return AssistantTurn(
            text="Done.",
            tokens_input=5,
            tokens_output=2,
            cache_creation_input_tokens=10,
            cache_read_input_tokens=3,
            raw_content=[{"type": "text", "text": "Done."}],
        )

    session = new_session("claude", "composer-2")
    text = await run_clone_turn(
        session, "hi", complete_fn=complete_fn, ask_user=lambda q: "n"
    )
    assert text == "Done."
    assert isinstance(calls[0]["system"], list)
    assert calls[0]["system"][0]["cache_control"]["type"] == "ephemeral"
    assert calls[0]["tools"][-1]["cache_control"]["type"] == "ephemeral"
    # Session cost should include cache pricing, not just bare input/output.
    assert session.cost_usd > 0


def test_select_clone_backend_requires_keys():
    from delegata.clone import select_clone_backend

    with pytest.raises(RuntimeError, match="No tool-capable engine"):
        select_clone_backend()


def test_cost_ceiling(monkeypatch):
    from delegata.clone import cost_ceiling

    monkeypatch.setenv("DELEGATA_CLONE_COST_CEILING", "1.5")
    assert cost_ceiling() == 1.5
    monkeypatch.setenv("DELEGATA_CLONE_COST_CEILING", "nope")
    assert cost_ceiling() == 2.0
