"""High-risk approvals follow policy. They do not replace it."""

from __future__ import annotations

import re

from ..policy import load_policy_rules
from ..sandbox import text_matches_denied
from ..types import TaskFile


def _matches(keywords: list[str], text: str) -> bool:
    if not keywords:
        return False
    pattern = re.compile(
        r"\b(" + "|".join(re.escape(keyword) for keyword in keywords) + r")\b",
        re.IGNORECASE,
    )
    return pattern.search(text) is not None


def task_text(task: TaskFile) -> str:
    return f"{task.frontmatter.title}\n{task.body}"


def is_high_risk(task: TaskFile) -> bool:
    """Ops tasks, external-action keywords, and sandbox denied patterns.

    A second confirmation is required before ``approve_task`` runs. The
    approval itself is still the policy function the CLI uses.
    """
    if task.frontmatter.type == "ops":
        return True
    text = task_text(task)
    rules = load_policy_rules()
    keywords = (rules.get("approval") or {}).get("external_action_keywords", [])
    if isinstance(keywords, list) and _matches([str(item) for item in keywords], text):
        return True
    return text_matches_denied(text) is not None
