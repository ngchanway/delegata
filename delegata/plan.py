import datetime
import json
import re
from copy import copy

from .agents import load_agent_profile
from .engines.index import get_engine, smart_select_engine_and_model
from .markdown import write_task_file
from .paths import PATHS
from .prompt import build_prompt
from .types import TaskFile, TaskFrontmatter


async def run_planning(goal: str) -> None:
    print(f"Planning goal: {goal}")

    # Create a synthetic task to invoke the planner agent
    task = TaskFile(
        path="",
        frontmatter=TaskFrontmatter(
            id="planning-session",
            title=f"Decompose Goal: {goal}",
            type="knowledge",
            status="running",
            priority="normal",
            agent="meta-planner",
            approval="auto",
            created=datetime.date.today().isoformat(),
        ),
        body=f"Decompose the following goal into a sequence of dependent sub-tasks:\n\n{goal}",
    )

    try:
        profile = load_agent_profile("meta-planner")
    except FileNotFoundError:
        print(
            "Error: agents/meta-planner.md not found. Restore it from the repository."
        )
        return

    prompt = build_prompt(profile, task, "")

    # Same smart engine/model selection as run.py (availability + complexity + cost)
    selected_engine, selected_model = smart_select_engine_and_model(
        task=task,
        preferred_engine=profile.engine,
        preferred_model=profile.model,
        runtime=profile.runtime,
    )
    runtime_profile = copy(profile)
    runtime_profile.engine = selected_engine
    runtime_profile.model = selected_model
    engine = get_engine(selected_engine)

    print(
        f"Calling meta-planner agent... (engine: {selected_engine}, model: {selected_model})"
    )
    result = await engine.run(task, runtime_profile, prompt)

    if result["status"] == "error":
        print(f"Planning failed: {result['summary']}")
        return

    summary = result["summary"]

    # Find JSON blocks in LLM response
    json_match = re.search(r"```json\s*\n([\s\S]*?)\n```", summary)
    if json_match:
        json_str = json_match.group(1).strip()
    else:
        # Fallback to search any bracket structure
        bracket_match = re.search(r"(\[\s*\{[\s\S]*\}\s*\])", summary)
        json_str = bracket_match.group(1).strip() if bracket_match else ""

    if not json_str:
        print("Error: Could not extract structured JSON task list from planner output.")
        print(f"Output was:\n{summary}")
        return

    try:
        subtasks = json.loads(json_str)
    except Exception as e:
        print(f"Error parsing task JSON: {e}")
        print(f"JSON string was:\n{json_str}")
        return

    print(f"\nGenerated {len(subtasks)} tasks:")
    for t_data in subtasks:
        # Ensure ID contains date prefix
        task_id = t_data.get("id")
        if not re.match(r"^\d{4}-\d{2}-\d{2}-", task_id):
            today = datetime.date.today().isoformat()
            task_id = f"{today}-{task_id}"

        fm = TaskFrontmatter(
            id=task_id,
            title=t_data.get("title", "Untitled Task"),
            type=t_data.get("type", "knowledge"),
            status="queued",
            priority=t_data.get("priority", "normal"),
            agent=t_data.get("agent", "research-default"),
            approval=t_data.get("approval", "auto"),
            created=datetime.date.today().isoformat(),
            depends_on=t_data.get("depends_on", []),
        )

        # Write task file to work
        work_path = PATHS.work / f"{task_id}.md"
        write_task_file(work_path, fm, t_data.get("body", ""))
        print(f"  [NEW] work/{task_id}.md - depends_on: {fm.depends_on}")
