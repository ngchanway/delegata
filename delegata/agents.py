import os
import re
from typing import Any

import yaml

from .paths import PATHS, defaults_root
from .types import AgentProfile, RuntimeKind

# Fallback routing used when policies/routing.yaml is missing or malformed.
DEFAULT_AGENT_BY_TYPE: dict[str, str] = {
    "code": "code-default",
    "knowledge": "research-default",
    "ops": "ops-default",
}

# Used only when policies/routing.yaml is missing. Real overrides live in that file
# (and in a same-named file under $DELEGATA_HOME).
PROJECT_AGENT_OVERRIDES: dict[str, dict[str, str]] = {}


def load_routing_rules() -> dict[str, Any]:
    """Load agent routing rules from policies/routing.yaml, falling back to defaults."""
    routing_path = PATHS.resolve_layered("policies", "routing.yaml")
    try:
        loaded = yaml.safe_load(routing_path.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            return loaded
    except (FileNotFoundError, yaml.YAMLError):
        pass
    return {
        "rules": [],
        "defaults": DEFAULT_AGENT_BY_TYPE,
        "project_overrides": PROJECT_AGENT_OVERRIDES,
    }


def parse_agent_frontmatter(raw: str) -> dict[str, Any]:
    """Extract YAML frontmatter from agent markdown"""
    fm_match = re.match(r"^---\s*\n(.*?)\n---\s*\n", raw, re.DOTALL)
    if not fm_match:
        return {}

    try:
        return yaml.safe_load(fm_match.group(1)) or {}
    except yaml.YAMLError as e:
        print(f"Warning: Failed to parse agent frontmatter: {e}")
        return {}


def get_user_teams() -> list[str]:
    """Get current user's team membership from DELEGATA_USER_TEAMS env var"""
    teams_str = os.environ.get("DELEGATA_USER_TEAMS", "")
    if not teams_str:
        return []
    return [t.strip().lower() for t in teams_str.split(",") if t.strip()]


def user_can_access_agent(
    profile: AgentProfile, user_teams: list[str] | None = None
) -> bool:
    """Check if user has access to agent based on team membership"""
    if user_teams is None:
        user_teams = get_user_teams()

    # Public agents (no teams specified or visibility=public)
    if profile.visibility == "public" or not profile.teams:
        return True

    # Team-scoped agents
    if profile.visibility == "team":
        # No team membership = no access to team agents
        if not user_teams:
            return False
        # User must be in at least ONE of the agent's teams
        return any(team in profile.teams for team in user_teams)

    # Private agents (future) are denied; anything else defaults to public
    return profile.visibility != "private"


def list_available_agents(user_teams: list[str] | None = None) -> list[str]:
    """List all agents accessible to current user"""
    if user_teams is None:
        user_teams = get_user_teams()

    available = []
    for agent_file in PATHS.iter_layered("agents", "*.md"):
        name = agent_file.stem
        try:
            profile = load_agent_profile(name)
            if user_can_access_agent(profile, user_teams):
                available.append(name)
        except (
            OSError,
            UnicodeError,
            TypeError,
            ValueError,
            KeyError,
            AttributeError,
        ) as e:
            # Skip malformed agents, log error
            print(f"Warning: Failed to load agent '{name}': {e}")
            continue

    return sorted(available)


def default_agent_for_type(task_type: str, project: str | None = None) -> str:
    routing = load_routing_rules()

    if project:
        overrides = (routing.get("project_overrides") or {}).get(project) or {}
        if task_type in overrides:
            return overrides[task_type]

    defaults = routing.get("defaults") or DEFAULT_AGENT_BY_TYPE
    return defaults.get(task_type, "research-default")


def infer_agent_from_context(
    title: str, body: str, project: str | None = None
) -> str | None:
    """Infer specialized agent from task content using policies/routing.yaml rules."""
    text = f"{title}\n{body}".lower()

    for rule in load_routing_rules().get("rules", []):
        match = rule.get("match") or {}
        rule_project = match.get("project")
        if rule_project and rule_project != project:
            continue
        keywords = match.get("keywords") or []
        if any(str(kw).lower() in text for kw in keywords):
            return rule.get("agent")

    return None


def extract_section(content: str, heading: str) -> str:
    pattern = rf"## {re.escape(heading)}\s*\n([\s\S]*?)(?=\n## |$)"
    match = re.search(pattern, content, re.IGNORECASE)
    return match.group(1).strip() if match else ""


def parse_runtime_block(section: str) -> dict[str, Any]:
    runtime_match = re.search(r"runtime:\s*(\w+)", section, re.IGNORECASE)
    cwd_match = re.search(r"cwd:\s*(.+)", section, re.IGNORECASE)
    model_match = re.search(r"model:\s*(\S+)", section, re.IGNORECASE)
    engine_match = re.search(r"engine:\s*(\S+)", section, re.IGNORECASE)

    repos: list[str] = []
    repo_lines = re.search(r"repos:\s*\n((?:\s*-\s*.+\n?)+)", section, re.IGNORECASE)
    if repo_lines:
        for line in repo_lines.group(1).splitlines():
            m = re.match(r"\s*-\s*(.+)", line)
            if m:
                repos.append(m.group(1).strip())

    # Default is advisory (text-only); local/cloud are tool-capable runtimes
    runtime_val: RuntimeKind = "advisory"
    if runtime_match:
        runtime_raw = runtime_match.group(1).lower()
        if runtime_raw == "local" or runtime_raw == "cloud":
            runtime_val = runtime_raw

    return {
        "runtime": runtime_val,
        "cwd": cwd_match.group(1).strip() if cwd_match else None,
        "repos": repos if repos else None,
        "model": model_match.group(1).strip() if model_match else "composer-2",
        "engine": engine_match.group(1).strip().lower() if engine_match else "gemini",
    }


def load_agent_profile(name: str) -> AgentProfile:
    path = PATHS.resolve_layered("agents", f"{name}.md")
    raw = path.read_text(encoding="utf-8")

    # Parse frontmatter for team metadata
    fm = parse_agent_frontmatter(raw)
    teams = fm.get("teams", [])
    if isinstance(teams, str):
        teams = [teams]

    preamble = extract_section(raw, "System preamble")
    runtime_section = extract_section(raw, "Runtime")
    runtime_parsed = parse_runtime_block(runtime_section)

    return AgentProfile(
        name=name,
        role=extract_section(raw, "Role"),
        when_to_use=extract_section(raw, "When to use"),
        preamble=preamble,
        runtime=runtime_parsed["runtime"],
        cwd=runtime_parsed["cwd"],
        repos=runtime_parsed["repos"],
        model=runtime_parsed["model"],
        engine=runtime_parsed["engine"],
        output_contract=extract_section(raw, "Output contract"),
        raw=raw,
        teams=teams,
        visibility=fm.get("visibility", "public"),
        tags=fm.get("tags", []),
    )


def resolve_cwd(profile: AgentProfile, task_repo: str | None = None) -> str:
    shipped = str(defaults_root())
    cwd = profile.cwd or shipped
    if "${task.repo}" in cwd:
        if not task_repo:
            raise ValueError("Task requires `repo` for code agent but none set")
        return task_repo
    if "${DELEGATA_ROOT}" in cwd:
        return shipped
    return cwd


def profile_from_ephemeral(
    spec: dict[str, Any], name: str = "ephemeral"
) -> AgentProfile:
    """Build an AgentProfile from a clone-spawned ephemeral specialist spec."""
    runtime_val: RuntimeKind = "advisory"
    runtime_raw = str(spec.get("runtime") or "advisory").lower()
    if runtime_raw == "local" or runtime_raw == "cloud" or runtime_raw == "advisory":
        runtime_val = runtime_raw
    return AgentProfile(
        name=name,
        role=str(spec.get("role") or "Ephemeral specialist"),
        when_to_use="Spawned by the clone for a one-off subtask",
        preamble=str(spec.get("preamble") or ""),
        runtime=runtime_val,
        model=str(spec.get("model") or "composer-2"),
        engine=str(spec.get("engine") or "gemini"),
        output_contract=str(spec.get("output_contract") or "Return a concise summary."),
        raw="",
        cwd=str(spec["cwd"]) if spec.get("cwd") is not None else None,
    )


def profile_for_task(task) -> AgentProfile:
    """Load the named profile, or synthesize one from ephemeral_spec."""
    spec = getattr(task.frontmatter, "ephemeral_spec", None)
    if spec:
        return profile_from_ephemeral(spec, name=task.frontmatter.agent or "ephemeral")
    return load_agent_profile(task.frontmatter.agent)
