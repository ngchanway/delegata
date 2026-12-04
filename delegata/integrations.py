"""Approval-gated integration adapters (L3).

Adapters are deliberately draft-only: they write artifacts under drafts/ for a
human to send or merge. Nothing leaves the machine. An adapter executes only
when enabled in policies/integrations.yaml AND the task's approval gate is
cleared (`approval: auto`, i.e. safe by policy or explicitly approved).
"""

import datetime
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from .paths import PATHS
from .types import TaskFile


def drafts_dir() -> Path:
    """Draft artifacts live under the personal home, not the checkout."""
    return PATHS.ensure("drafts")


@dataclass
class IntegrationRecord:
    adapter: str
    status: str  # "delivered" | "skipped" | "error"
    detail: str


class IntegrationAdapter(ABC):
    name: str = "adapter"

    @abstractmethod
    def deliver(self, task: TaskFile, summary: str) -> str:
        """Produce the draft artifact; returns a human-readable detail string."""


class _DraftFileAdapter(IntegrationAdapter):
    """Base for adapters that write a draft file for a human to act on."""

    subdir: str = "misc"
    header: str = "Draft"

    def deliver(self, task: TaskFile, summary: str) -> str:
        out_dir = drafts_dir() / self.subdir
        out_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.datetime.now().strftime("%Y%m%dT%H%M%S")
        path = out_dir / f"{task.frontmatter.id}-{stamp}.md"
        path.write_text(
            f"# {self.header}: {task.frontmatter.title}\n\n"
            f"Task: {task.frontmatter.id}\n\n---\n\n{summary}\n",
            encoding="utf-8",
        )
        return f"draft written to {path}"


class SlackDraftAdapter(_DraftFileAdapter):
    name = "slack-draft"
    subdir = "slack"
    header = "Slack draft (send manually)"


class EmailDraftAdapter(_DraftFileAdapter):
    name = "email-draft"
    subdir = "email"
    header = "Email draft (send manually)"


class GithubDraftAdapter(_DraftFileAdapter):
    name = "github-draft"
    subdir = "github"
    header = "PR draft (open manually)"


ADAPTERS: dict[str, IntegrationAdapter] = {
    adapter.name: adapter
    for adapter in (SlackDraftAdapter(), EmailDraftAdapter(), GithubDraftAdapter())
}


def load_integrations_config() -> dict[str, Any]:
    path = PATHS.resolve_layered("policies", "integrations.yaml")
    try:
        loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            return loaded
    except (FileNotFoundError, yaml.YAMLError):
        pass
    return {}


def adapter_enabled(name: str, config: dict[str, Any] | None = None) -> bool:
    config = config if config is not None else load_integrations_config()
    return bool((config.get(name) or {}).get("enabled", False))


def dispatch_integrations(task: TaskFile, summary: str) -> list[IntegrationRecord]:
    """Run the task's declared adapters, honoring enablement and approval gates."""
    records: list[IntegrationRecord] = []
    config = load_integrations_config()

    for name in task.frontmatter.integrations:
        adapter = ADAPTERS.get(name)
        if adapter is None:
            records.append(
                IntegrationRecord(name, "error", f"Unknown adapter '{name}'")
            )
            continue
        if not adapter_enabled(name, config):
            records.append(
                IntegrationRecord(
                    name, "skipped", "disabled in policies/integrations.yaml"
                )
            )
            continue
        if task.frontmatter.approval != "auto":
            records.append(
                IntegrationRecord(
                    name,
                    "skipped",
                    "task approval gate not cleared (run `delegata approve`)",
                )
            )
            continue
        try:
            detail = adapter.deliver(task, summary)
            records.append(IntegrationRecord(name, "delivered", detail))
        except Exception as e:
            records.append(IntegrationRecord(name, "error", str(e)))

    return records
