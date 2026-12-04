"""Project registry: resolves capture tags and project names to repos/agents."""

from pathlib import Path
from typing import Any

import yaml

from .paths import PATHS


def load_project_registry() -> dict[str, dict[str, Any]]:
    """Load projects/registry.yaml. Returns {} when missing or malformed."""
    registry_path = PATHS.resolve_layered("projects", "registry.yaml")
    try:
        loaded = yaml.safe_load(registry_path.read_text(encoding="utf-8"))
        if isinstance(loaded, dict) and isinstance(loaded.get("projects"), dict):
            return loaded["projects"]
    except (FileNotFoundError, yaml.YAMLError):
        pass
    return {}


def resolve_project_tag(tag: str) -> str | None:
    """Map a capture tag (project name or alias) to a canonical project name."""
    tag = tag.lower()
    registry = load_project_registry()
    if tag in registry:
        return tag
    for name, entry in registry.items():
        aliases = [str(a).lower() for a in (entry or {}).get("aliases", [])]
        if tag in aliases:
            return name
    return None


def project_repo(project: str | None) -> str | None:
    if not project:
        return None
    entry = load_project_registry().get(project) or {}
    return entry.get("repo")


def project_default_agent(project: str | None) -> str | None:
    if not project:
        return None
    entry = load_project_registry().get(project) or {}
    return entry.get("default_agent")


def validate_project_registry() -> list[str]:
    """Validate registry structure and that repo paths exist. Returns problems."""
    problems: list[str] = []
    registry_path = PATHS.resolve_layered("projects", "registry.yaml")
    if not registry_path.exists():
        return [f"Registry not found: {registry_path}"]

    try:
        loaded = yaml.safe_load(registry_path.read_text(encoding="utf-8"))
    except yaml.YAMLError as e:
        return [f"Registry is not valid YAML: {e}"]

    projects = (loaded or {}).get("projects")
    if not isinstance(projects, dict) or not projects:
        return ["Registry must contain a non-empty 'projects' mapping"]

    for name, entry in projects.items():
        entry = entry or {}
        repo = entry.get("repo")
        if not repo:
            problems.append(f"{name}: missing 'repo'")
        elif not Path(repo).is_absolute():
            problems.append(f"{name}: repo must be an absolute path ({repo})")
        elif not Path(repo).exists():
            problems.append(f"{name}: repo path does not exist ({repo})")
    return problems
