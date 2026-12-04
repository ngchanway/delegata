"""Markdown memory files for the clone (identity, preferences, people, decisions)."""

from pathlib import Path

from .paths import PATHS

MEMORY_FILES = ("identity", "preferences", "people", "decisions")


def memory_dir() -> Path:
    PATHS.memory.mkdir(parents=True, exist_ok=True)
    return PATHS.memory


def memory_path(name: str) -> Path:
    stem = name.replace(".md", "").strip().lower()
    if stem not in MEMORY_FILES:
        raise ValueError(
            f"Unknown memory file '{name}'. Valid: {', '.join(MEMORY_FILES)}"
        )
    return memory_dir() / f"{stem}.md"


def list_memory() -> list[dict[str, str]]:
    """Short descriptions for the clone system prompt (progressive disclosure)."""
    items = []
    for stem in MEMORY_FILES:
        path = memory_dir() / f"{stem}.md"
        preview = ""
        if path.exists():
            lines = [
                line.strip()
                for line in path.read_text(encoding="utf-8").splitlines()
                if line.strip() and not line.startswith("#")
            ]
            preview = (lines[0][:120] if lines else "") or "(empty)"
        else:
            preview = "(missing)"
        items.append({"name": stem, "description": preview})
    return items


def read_memory(name: str) -> str:
    path = memory_path(name)
    if not path.exists():
        return f"(no {path.name} yet)"
    return path.read_text(encoding="utf-8")


def append_memory(name: str, text: str) -> str:
    path = memory_path(name)
    path.parent.mkdir(parents=True, exist_ok=True)
    existing = path.read_text(encoding="utf-8") if path.exists() else f"# {name}\n\n"
    addition = text.strip()
    if not addition:
        raise ValueError("Nothing to append")
    if not existing.endswith("\n"):
        existing += "\n"
    path.write_text(f"{existing}\n{addition}\n", encoding="utf-8")
    return str(path)
