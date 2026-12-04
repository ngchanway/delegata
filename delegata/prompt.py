from .paths import PATHS
from .types import AgentProfile, TaskFile


def load_project_context(project_name: str | None = None) -> str:
    if not project_name:
        return ""
    path = PATHS.resolve_layered("projects", f"{project_name}.md")
    try:
        content = path.read_text(encoding="utf-8")
        return f"\n\n## Project context ({project_name})\n\n{content}"
    except (OSError, UnicodeError):
        return ""


def build_prompt(profile: AgentProfile, task: TaskFile, project_context: str) -> str:
    parts = [
        "# Agent instructions",
        profile.preamble,
        "",
        "## Output contract",
        profile.output_contract,
        project_context,
        "",
        "# Task",
        f"**ID:** {task.frontmatter.id}",
        f"**Title:** {task.frontmatter.title}",
        "",
        task.body,
    ]
    return "\n".join(parts)
