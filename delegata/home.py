"""Scaffold the personal data directory outside the repository."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import yaml

from .paths import (
    config_file,
    defaults_root,
    detect_checkout_root,
    env_example_path,
    home_inside_repo,
    home_resolution,
)

PLACEHOLDER_REPO = "/path/to/delegata"

CREATED_DIRS = (
    "inbox",
    "work",
    "runs",
    "sessions",
    "traces",
    "drafts",
    "memory",
    "projects",
    "improvements",
    "logs",
    "agents",
    "skills",
    "policies",
    "evals",
)

HOME_README = """\
# Delegata home

This directory is personal state for Delegata. It is outside the git checkout.

- `memory/`, `work/`, `inbox/`, `runs/`, `sessions/`, `traces/`, `drafts/`,
  `improvements/`, and `logs/` are yours alone. Local FTS5 search uses
  `memory_index.sqlite` here (`delegata memory reindex`).
- `agents/`, `skills/`, `policies/`, `evals/`, and `projects/` override the
  generic files shipped with the package (or repository). A file with the same
  relative path replaces the shipped copy. Extra files are added.
- Do not commit this directory.

Created by `delegata init`.
"""


def init_home(
    home: Path | None = None,
    *,
    save_config: bool = False,
    force: bool = False,
) -> Path:
    """Create home and copy shipped examples. Existing files are kept.

    Raises ValueError when the target is inside the repository checkout
    (or the packaged defaults tree for a wheel install).
    """
    if home is None:
        target, _source = home_resolution()
    else:
        target = Path(home).expanduser().resolve()

    if home_inside_repo(target):
        raise ValueError(
            f"Refusing to initialise {target} because it is inside the repository. "
            "Use a directory outside the checkout. The default is ~/.delegata."
        )

    target.mkdir(parents=True, exist_ok=True)
    for name in CREATED_DIRS:
        (target / name).mkdir(parents=True, exist_ok=True)

    _copy_examples(target, force=force)
    _copy_registry(target, force=force)
    _copy_env_example(target, force=force)

    readme = target / "README.md"
    if force or not readme.exists():
        readme.write_text(HOME_README, encoding="utf-8")

    (target / ".initialized").write_text("delegata-home\n", encoding="utf-8")

    if save_config:
        write_home_config(target)
    return target


def write_home_config(home: Path) -> Path:
    """Record ``home:`` in the XDG config file. ``DELEGATA_HOME`` still wins."""
    path = config_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    payload: dict[str, Any] = {}
    if path.is_file():
        try:
            loaded = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        except yaml.YAMLError:
            loaded = {}
        if isinstance(loaded, dict):
            payload = dict(loaded)
    payload["home"] = str(home)
    header = (
        "# Delegata user config.\n"
        "# Precedence: DELEGATA_HOME, then home: below, then ~/.delegata.\n"
    )
    path.write_text(header + yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")
    return path


def _copy_examples(home: Path, *, force: bool) -> None:
    example_root = defaults_root() / "examples" / "home"
    if not example_root.is_dir():
        return
    for source in example_root.rglob("*.example"):
        rel = source.relative_to(example_root)
        dest_rel = Path(str(rel)[: -len(".example")])
        dest = home / dest_rel
        if dest.exists() and not force:
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(source.read_text(encoding="utf-8"), encoding="utf-8")


def _copy_registry(home: Path, *, force: bool) -> None:
    dest = home / "projects" / "registry.yaml"
    if dest.exists() and not force:
        return
    source = defaults_root() / "projects" / "registry.yaml"
    if not source.is_file():
        return
    text = source.read_text(encoding="utf-8")
    # Only rewrite the placeholder when running from a source checkout.
    # Wheel installs leave /path/to/delegata for the user to edit.
    checkout = detect_checkout_root()
    if checkout is not None:
        text = text.replace(PLACEHOLDER_REPO, str(checkout))
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(text, encoding="utf-8")


def _copy_env_example(home: Path, *, force: bool) -> None:
    dest = home / ".env"
    if dest.exists() and not force:
        return
    source = env_example_path()
    if source.is_file():
        dest.write_text(source.read_text(encoding="utf-8"), encoding="utf-8")


def home_is_initialized(home: Path | None = None) -> bool:
    target = home if home is not None else home_resolution()[0]
    return (target / ".initialized").is_file()


def config_source_label() -> str:
    _home, source = home_resolution()
    if source == "env" and os.environ.get("DELEGATA_HOME"):
        return "env DELEGATA_HOME"
    if source == "config":
        return f"config {config_file()}"
    return "default ~/.delegata"
