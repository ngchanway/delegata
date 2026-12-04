"""On-demand skills for the clone (playbooks, not processes)."""

from dataclasses import dataclass
from pathlib import Path

import yaml

from .paths import PATHS


@dataclass
class Skill:
    name: str
    description: str
    body: str
    path: Path


def _parse_skill(path: Path) -> Skill:
    raw = path.read_text(encoding="utf-8")
    description = ""
    body = raw
    if raw.startswith("---"):
        parts = raw.split("---", 2)
        if len(parts) >= 3:
            try:
                fm = yaml.safe_load(parts[1]) or {}
            except yaml.YAMLError:
                fm = {}
            description = str(fm.get("description") or "")
            body = parts[2].strip()
    if not description:
        for line in body.splitlines():
            if line.strip() and not line.startswith("#"):
                description = line.strip()[:160]
                break
    return Skill(name=path.stem, description=description, body=body, path=path)


def list_skills() -> list[dict[str, str]]:
    items = []
    for path in PATHS.iter_layered("skills", "*.md"):
        skill = _parse_skill(path)
        items.append({"name": skill.name, "description": skill.description})
    return items


def load_skill(name: str) -> Skill:
    stem = name.replace(".md", "").strip()
    path = PATHS.resolve_layered("skills", f"{stem}.md")
    if not path.exists():
        raise FileNotFoundError(f"Skill not found: {stem}")
    return _parse_skill(path)
