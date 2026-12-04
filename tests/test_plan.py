"""Tests for goal decomposition via the meta-planner (delegata/plan.py)."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from delegata import plan as plan_mod
from delegata.tasks import list_work_tasks

PLANNER_AGENT_MD = """\
## Role

Meta planner.

## System preamble

You decompose goals.

## Runtime

```yaml
runtime: local
model: composer-2
engine: claude
```

## Output contract

Return JSON.
"""


@pytest.fixture
def planner_agent(tmp_paths):
    (tmp_paths / "agents" / "meta-planner.md").write_text(
        PLANNER_AGENT_MD, encoding="utf-8"
    )


def planner_result(summary):
    return {
        "status": "completed",
        "summary": summary,
        "error": None,
        "runId": "plan-1",
        "agentId": "planner",
        "tokens_input": 1,
        "tokens_output": 1,
        "tokens_total": 2,
        "cost_usd": 0.0,
        "model": "test",
    }


def mock_engine(result):
    engine = MagicMock()
    engine.run = AsyncMock(return_value=result)
    return engine


SUBTASKS_JSON = """Here is the plan:

```json
[
  {"id": "setup-db", "title": "Set up database", "type": "code",
   "priority": "high", "agent": "code-default", "approval": "auto",
   "body": "Create schema", "depends_on": []},
  {"id": "add-api", "title": "Add API", "type": "code",
   "priority": "normal", "agent": "code-default", "approval": "auto",
   "body": "Build endpoints", "depends_on": ["setup-db"]}
]
```
"""


@pytest.mark.asyncio
async def test_planning_creates_dependent_tasks(tmp_paths, planner_agent):
    with patch.object(
        plan_mod, "get_engine", return_value=mock_engine(planner_result(SUBTASKS_JSON))
    ):
        await plan_mod.run_planning("Build a service")

    tasks = {t.frontmatter.id: t for t in list_work_tasks()}
    assert len(tasks) == 2

    # IDs get a date prefix
    setup = next(t for t in tasks.values() if t.frontmatter.title == "Set up database")
    api = next(t for t in tasks.values() if t.frontmatter.title == "Add API")
    assert setup.frontmatter.id.endswith("setup-db")
    assert setup.frontmatter.status == "queued"
    assert api.frontmatter.depends_on == ["setup-db"]


@pytest.mark.asyncio
async def test_planning_parses_bare_json_array(tmp_paths, planner_agent):
    bare = '[{"id": "only-task", "title": "T", "type": "knowledge", "body": "b", "depends_on": []}]'
    with patch.object(
        plan_mod, "get_engine", return_value=mock_engine(planner_result(bare))
    ):
        await plan_mod.run_planning("Goal")

    assert len(list_work_tasks()) == 1


@pytest.mark.asyncio
async def test_planning_handles_unparseable_output(tmp_paths, planner_agent, capsys):
    with patch.object(
        plan_mod, "get_engine", return_value=mock_engine(planner_result("no json here"))
    ):
        await plan_mod.run_planning("Goal")

    assert list_work_tasks() == []
    assert "Could not extract" in capsys.readouterr().out


@pytest.mark.asyncio
async def test_planning_handles_engine_error(tmp_paths, planner_agent, capsys):
    error = planner_result("")
    error.update(status="error", summary="rate limited")
    with patch.object(plan_mod, "get_engine", return_value=mock_engine(error)):
        await plan_mod.run_planning("Goal")

    assert list_work_tasks() == []
    assert "Planning failed" in capsys.readouterr().out


@pytest.mark.asyncio
async def test_planning_missing_agent_profile(tmp_paths, capsys):
    await plan_mod.run_planning("Goal")
    assert "meta-planner.md not found" in capsys.readouterr().out
