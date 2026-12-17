import datetime
import math
import re
from dataclasses import dataclass
from typing import Any, Literal, cast

import yaml

from .deps import build_task_index, dependencies_satisfied
from .paths import PATHS
from .types import Approval, TaskFile, TaskFrontmatter, TaskStatus, TaskType

# Fail-closed: a pending approval that times out stays blocked. Never auto-approve.
APPROVAL_TIMEOUT_FALLBACKS = frozenset({"stay_blocked"})
DEFAULT_REMINDER_AFTER_HOURS = 4.0
DEFAULT_TIMEOUT_AFTER_HOURS = 24.0
DEFAULT_TIMEOUT_FALLBACK = "stay_blocked"

CRITIC_MODES = frozenset({"off", "unreviewed", "always"})
CriticMode = Literal["off", "unreviewed", "always"]
DEFAULT_CRITIC_MODE: CriticMode = "unreviewed"
DEFAULT_CRITIC_MAX_DAILY_USD = 0.50
DEFAULT_CRITIC_TIMEOUT_SECONDS = 60.0
# Daemon daily spend cap: null / omitted / false → disabled. A finite number
# (including 0) enables the fail-closed gate. Invalid values fail validation and
# fail closed at runtime rather than allowing unbounded spend.
DEFAULT_MAX_DAILY_COST_USD: float | None = None

# Fallback rules used when policies/rules.yaml is missing or malformed.
# Kept in sync with the shipped rules file.
DEFAULT_RULES: dict[str, Any] = {
    "type_inference": {
        "code": [
            "bug",
            "fix",
            "refactor",
            "implement",
            "pr",
            "pull request",
            "test",
            "code",
            "repo",
            "typescript",
            "python",
        ],
        "knowledge": [
            "research",
            "summarize",
            "summary",
            "compare",
            "analyze",
            "document",
            "write up",
            "best practices",
        ],
        "ops": [
            "email",
            "slack",
            "schedule",
            "meeting",
            "follow-up",
            "follow up",
            "checklist",
            "draft reply",
            "weekly review",
        ],
    },
    "default_type": "knowledge",
    "approval": {
        "required_types": ["ops"],
        "external_action_keywords": [
            "send",
            "email",
            "slack",
            "deploy",
            "production",
            "delete",
            "merge",
            "force-push",
            "force push",
            "purchase",
            "billing",
        ],
        "reminder_after_hours": DEFAULT_REMINDER_AFTER_HOURS,
        "timeout_after_hours": DEFAULT_TIMEOUT_AFTER_HOURS,
        "timeout_fallback": DEFAULT_TIMEOUT_FALLBACK,
    },
    "status_after_success": {
        "done": [{"type": "knowledge", "approval": "auto"}],
    },
    "auto_done": [
        {"type": "knowledge", "approval": "auto", "complexity": ["fast", "ultra-fast"]},
    ],
    "critic": {
        "mode": DEFAULT_CRITIC_MODE,
        "max_daily_usd": DEFAULT_CRITIC_MAX_DAILY_USD,
        "timeout_seconds": DEFAULT_CRITIC_TIMEOUT_SECONDS,
    },
    # Optional daemon spend cap (USD) for the UTC calendar day. Null = disabled.
    "max_daily_cost_usd": DEFAULT_MAX_DAILY_COST_USD,
}


@dataclass(frozen=True)
class CriticPolicy:
    """Layer B critic settings from ``policies/rules.yaml``."""

    mode: CriticMode
    max_daily_usd: float
    timeout_seconds: float


@dataclass(frozen=True)
class DaemonSpendPolicy:
    """Daemon daily spend cap from ``policies/rules.yaml``.

    ``max_daily_cost_usd`` is ``None`` when the cap is disabled. ``invalid`` is
    True when a value was present but not a finite non-negative number, or when
    ``rules.yaml`` exists but cannot be read/parsed — callers must fail closed
    (block daemon runs) rather than treat that as disabled.
    """

    max_daily_cost_usd: float | None
    invalid: bool = False
    reason: str = ""


@dataclass(frozen=True)
class ApprovalWaitingPolicy:
    """Reminder and timeout for a queued ``approval: required`` task.

    ``None`` durations mean that step is disabled. ``fallback`` is always a
    value from ``APPROVAL_TIMEOUT_FALLBACKS`` (today only ``stay_blocked``).
    """

    reminder_after: datetime.timedelta | None
    timeout_after: datetime.timedelta | None
    fallback: str
    reminder_hours: float | None = None
    timeout_hours: float | None = None


def _parse_hours(raw: object, *, field: str) -> tuple[float | None, list[str]]:
    """Parse a duration-in-hours field.

    ``0``, ``false``, or ``null`` → disabled (``None`` hours). Positive numbers
    are enabled. ``True`` and other non-numbers are validation problems.
    """
    if raw is None or raw is False:
        return None, []
    if isinstance(raw, bool):
        return None, [
            f"approval.{field} must be a non-negative number "
            "(or 0/false/null to disable)"
        ]
    if isinstance(raw, (int, float)):
        if raw < 0:
            return None, [f"approval.{field} must be >= 0"]
        if raw == 0:
            return None, []
        return float(raw), []
    return None, [
        f"approval.{field} must be a non-negative number (or 0/false/null to disable)"
    ]


def approval_waiting_policy(
    rules: dict[str, Any] | None = None,
) -> ApprovalWaitingPolicy:
    """Reminder/timeout settings from policy, with fail-closed defaults.

    Omitted keys use the shipped defaults (4h reminder, 24h timeout,
    ``stay_blocked``). Invalid fallback values fall back to ``stay_blocked``
    rather than auto-approving.
    """
    loaded = rules if rules is not None else load_policy_rules()
    approval = loaded.get("approval") if isinstance(loaded, dict) else None
    section = approval if isinstance(approval, dict) else {}

    if "reminder_after_hours" in section:
        parsed, problems = _parse_hours(
            section["reminder_after_hours"], field="reminder_after_hours"
        )
        # Invalid values fall back to the default rather than disabling quietly.
        reminder_hours = DEFAULT_REMINDER_AFTER_HOURS if problems else parsed
    else:
        reminder_hours = DEFAULT_REMINDER_AFTER_HOURS

    if "timeout_after_hours" in section:
        parsed, problems = _parse_hours(
            section["timeout_after_hours"], field="timeout_after_hours"
        )
        timeout_hours = DEFAULT_TIMEOUT_AFTER_HOURS if problems else parsed
    else:
        timeout_hours = DEFAULT_TIMEOUT_AFTER_HOURS

    raw_fallback = section.get("timeout_fallback", DEFAULT_TIMEOUT_FALLBACK)
    fallback = (
        raw_fallback
        if isinstance(raw_fallback, str) and raw_fallback in APPROVAL_TIMEOUT_FALLBACKS
        else DEFAULT_TIMEOUT_FALLBACK
    )

    return ApprovalWaitingPolicy(
        reminder_after=(
            datetime.timedelta(hours=reminder_hours)
            if reminder_hours is not None
            else None
        ),
        timeout_after=(
            datetime.timedelta(hours=timeout_hours)
            if timeout_hours is not None
            else None
        ),
        fallback=fallback,
        reminder_hours=reminder_hours,
        timeout_hours=timeout_hours,
    )


def load_policy_rules() -> dict[str, Any]:
    """Load policy rules from policies/rules.yaml, falling back to defaults."""
    rules_path = PATHS.resolve_layered("policies", "rules.yaml")
    try:
        loaded = yaml.safe_load(rules_path.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            return loaded
    except FileNotFoundError:
        pass
    except yaml.YAMLError:
        pass
    return DEFAULT_RULES


def validate_policy_rules() -> list[str]:
    """Validate the rules file structure. Returns a list of problems (empty if valid)."""
    problems: list[str] = []
    rules_path = PATHS.resolve_layered("policies", "rules.yaml")
    if not rules_path.exists():
        return [f"Rules file not found: {rules_path} (built-in defaults will be used)"]

    try:
        rules = yaml.safe_load(rules_path.read_text(encoding="utf-8"))
    except yaml.YAMLError as e:
        return [f"Rules file is not valid YAML: {e}"]

    if not isinstance(rules, dict):
        return ["Rules file must be a YAML mapping"]

    valid_types = {"code", "knowledge", "ops"}

    type_inference = rules.get("type_inference")
    if not isinstance(type_inference, dict) or not type_inference:
        problems.append("Missing or empty 'type_inference' section")
    else:
        for task_type, keywords in type_inference.items():
            if task_type not in valid_types:
                problems.append(f"type_inference: unknown task type '{task_type}'")
            if not isinstance(keywords, list) or not keywords:
                problems.append(f"type_inference.{task_type}: must be a non-empty list")

    if rules.get("default_type") not in valid_types:
        problems.append("'default_type' must be one of code/knowledge/ops")

    approval = rules.get("approval")
    if not isinstance(approval, dict):
        problems.append("Missing 'approval' section")
    else:
        for t in approval.get("required_types", []):
            if t not in valid_types:
                problems.append(f"approval.required_types: unknown task type '{t}'")
        if not isinstance(approval.get("external_action_keywords", []), list):
            problems.append("approval.external_action_keywords must be a list")

        reminder_hours: float | None = DEFAULT_REMINDER_AFTER_HOURS
        timeout_hours: float | None = DEFAULT_TIMEOUT_AFTER_HOURS
        if "reminder_after_hours" in approval:
            reminder_hours, hour_problems = _parse_hours(
                approval["reminder_after_hours"], field="reminder_after_hours"
            )
            problems.extend(hour_problems)
        if "timeout_after_hours" in approval:
            timeout_hours, hour_problems = _parse_hours(
                approval["timeout_after_hours"], field="timeout_after_hours"
            )
            problems.extend(hour_problems)
        if (
            reminder_hours is not None
            and timeout_hours is not None
            and reminder_hours >= timeout_hours
        ):
            problems.append(
                "approval.reminder_after_hours must be less than "
                "approval.timeout_after_hours when both are enabled"
            )

        if "timeout_fallback" in approval:
            fallback = approval["timeout_fallback"]
            if fallback not in APPROVAL_TIMEOUT_FALLBACKS:
                allowed = ", ".join(sorted(APPROVAL_TIMEOUT_FALLBACKS))
                problems.append(
                    f"approval.timeout_fallback must be one of: {allowed} "
                    f"(got {fallback!r})"
                )

    done_rules = (rules.get("status_after_success") or {}).get("done", [])
    for rule in done_rules:
        if not isinstance(rule, dict):
            problems.append("status_after_success.done entries must be mappings")
            continue
        if rule.get("type") not in valid_types:
            problems.append(
                f"status_after_success.done: unknown task type '{rule.get('type')}'"
            )
        # Safety invariant from delegation.md: ops output always needs review
        if rule.get("type") == "ops":
            problems.append("status_after_success.done must not include ops tasks")

    for rule in rules.get("auto_done", []):
        if not isinstance(rule, dict):
            problems.append("auto_done entries must be mappings")
            continue
        if rule.get("type") == "ops":
            problems.append("auto_done must not include ops tasks (delegation.md)")

    problems.extend(_validate_critic_section(rules.get("critic")))
    problems.extend(_validate_max_daily_cost_usd(rules.get("max_daily_cost_usd")))

    return problems


def _validate_max_daily_cost_usd(raw: object) -> list[str]:
    """Validate optional top-level ``max_daily_cost_usd`` (null disables)."""
    if raw is None or raw is False:
        return []
    if isinstance(raw, bool):
        return ["max_daily_cost_usd must be a finite non-negative number or null"]
    if not isinstance(raw, (int, float)):
        return ["max_daily_cost_usd must be a finite non-negative number or null"]
    if not math.isfinite(raw) or raw < 0:
        return ["max_daily_cost_usd must be a finite non-negative number or null"]
    return []


def _validate_critic_section(critic: object) -> list[str]:
    """Validate the optional ``critic:`` block in rules.yaml."""
    if critic is None:
        return []
    if not isinstance(critic, dict):
        return ["critic must be a mapping"]

    problems: list[str] = []
    if "mode" in critic:
        mode = critic["mode"]
        # YAML 1.1 parses bare `off`/`on` as booleans; treat False as "off".
        if mode is False:
            mode = "off"
        if mode is True or mode not in CRITIC_MODES:
            allowed = ", ".join(sorted(CRITIC_MODES))
            problems.append(f"critic.mode must be one of: {allowed} (got {mode!r})")

    if "max_daily_usd" in critic:
        raw = critic["max_daily_usd"]
        if isinstance(raw, bool) or not isinstance(raw, (int, float)):
            problems.append("critic.max_daily_usd must be a finite non-negative number")
        elif not math.isfinite(raw) or raw < 0:
            problems.append("critic.max_daily_usd must be a finite non-negative number")

    if "timeout_seconds" in critic:
        raw = critic["timeout_seconds"]
        if isinstance(raw, bool) or not isinstance(raw, (int, float)):
            problems.append("critic.timeout_seconds must be a finite positive number")
        elif not math.isfinite(raw) or raw <= 0:
            problems.append("critic.timeout_seconds must be a finite positive number")

    return problems


def critic_policy(rules: dict[str, Any] | None = None) -> CriticPolicy:
    """Layer B settings from policy, with fail-closed defaults."""
    loaded = rules if rules is not None else load_policy_rules()
    section = loaded.get("critic") if isinstance(loaded, dict) else None
    data = section if isinstance(section, dict) else {}

    mode_raw = data.get("mode", DEFAULT_CRITIC_MODE)
    # YAML 1.1 parses bare `off` as False; accept that as mode "off".
    if mode_raw is False:
        mode_raw = "off"
    if isinstance(mode_raw, str) and mode_raw in CRITIC_MODES:
        mode = cast(CriticMode, mode_raw)
    else:
        mode = DEFAULT_CRITIC_MODE

    max_daily = data.get("max_daily_usd", DEFAULT_CRITIC_MAX_DAILY_USD)
    if (
        isinstance(max_daily, bool)
        or not isinstance(max_daily, (int, float))
        or not math.isfinite(max_daily)
        or max_daily < 0
    ):
        max_daily = DEFAULT_CRITIC_MAX_DAILY_USD

    timeout = data.get("timeout_seconds", DEFAULT_CRITIC_TIMEOUT_SECONDS)
    if (
        isinstance(timeout, bool)
        or not isinstance(timeout, (int, float))
        or not math.isfinite(timeout)
        or timeout <= 0
    ):
        timeout = DEFAULT_CRITIC_TIMEOUT_SECONDS

    return CriticPolicy(
        mode=mode,
        max_daily_usd=float(max_daily),
        timeout_seconds=float(timeout),
    )


def _daemon_spend_from_mapping(loaded: dict[str, Any]) -> DaemonSpendPolicy:
    if "max_daily_cost_usd" not in loaded:
        return DaemonSpendPolicy(max_daily_cost_usd=None, invalid=False)
    raw = loaded.get("max_daily_cost_usd")
    if raw is None or raw is False:
        return DaemonSpendPolicy(max_daily_cost_usd=None, invalid=False)
    if isinstance(raw, bool):
        return DaemonSpendPolicy(
            max_daily_cost_usd=None,
            invalid=True,
            reason="max_daily_cost_usd must be a finite non-negative number or null",
        )
    if not isinstance(raw, (int, float)) or not math.isfinite(raw) or raw < 0:
        return DaemonSpendPolicy(
            max_daily_cost_usd=None,
            invalid=True,
            reason="max_daily_cost_usd must be a finite non-negative number or null",
        )
    return DaemonSpendPolicy(max_daily_cost_usd=float(raw), invalid=False)


def daemon_spend_policy(rules: dict[str, Any] | None = None) -> DaemonSpendPolicy:
    """Daemon ``max_daily_cost_usd`` from policy.

    Omitted / null / false → disabled (``max_daily_cost_usd=None``,
    ``invalid=False``). A finite non-negative number enables the cap. Any other
    value sets ``invalid=True`` so the daemon can fail closed.

    When ``rules`` is omitted and ``policies/rules.yaml`` exists but is
    unreadable or not valid YAML, returns ``invalid=True`` (fail closed) rather
    than falling back to ``DEFAULT_RULES`` and silently disabling the cap.
    """
    if rules is not None:
        if not isinstance(rules, dict):
            return DaemonSpendPolicy(
                max_daily_cost_usd=None,
                invalid=True,
                reason="policy rules must be a mapping",
            )
        return _daemon_spend_from_mapping(rules)

    rules_path = PATHS.resolve_layered("policies", "rules.yaml")
    if not rules_path.exists():
        return _daemon_spend_from_mapping(DEFAULT_RULES)
    try:
        text = rules_path.read_text(encoding="utf-8")
    except OSError as exc:
        return DaemonSpendPolicy(
            max_daily_cost_usd=None,
            invalid=True,
            reason=f"cannot read rules.yaml: {exc}",
        )
    try:
        loaded = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        return DaemonSpendPolicy(
            max_daily_cost_usd=None,
            invalid=True,
            reason=f"rules.yaml is not valid YAML: {exc}",
        )
    if not isinstance(loaded, dict):
        return DaemonSpendPolicy(
            max_daily_cost_usd=None,
            invalid=True,
            reason="rules.yaml must be a YAML mapping",
        )
    return _daemon_spend_from_mapping(loaded)


def would_skip_human_review(
    task: TaskFrontmatter,
    *,
    complexity: str | None = None,
    runtime: str | None = None,
) -> bool:
    """True when policy would otherwise skip human review after a successful run.

    Used by ``critic.mode: unreviewed`` to decide whether Layer B must run.
    """
    if status_after_success(task.approval, task.type) == "done":
        return True
    return matches_auto_done(task, complexity=complexity, runtime=runtime)


def layer_b_required(
    task: TaskFrontmatter,
    *,
    complexity: str | None = None,
    runtime: str | None = None,
    rules: dict[str, Any] | None = None,
) -> bool:
    """Whether Layer B should run after Layer A passes for this task."""
    policy = critic_policy(rules)
    if policy.mode == "off":
        return False
    if policy.mode == "always":
        return True
    return would_skip_human_review(task, complexity=complexity, runtime=runtime)


def _keyword_pattern(keywords: list[str]) -> re.Pattern[str]:
    escaped = [re.escape(kw) for kw in keywords]
    return re.compile(r"\b(" + "|".join(escaped) + r")\b", re.IGNORECASE)


def default_approval_for_type(task_type: TaskType) -> Approval:
    # Hard invariant: an overlay cannot make ops tasks auto-approved.
    if task_type == "ops":
        return "required"
    rules = load_policy_rules()
    required_types = (rules.get("approval") or {}).get("required_types", ["ops"])
    if task_type in required_types:
        return "required"
    return "auto"


def needs_approval_before_run(task: TaskFrontmatter) -> bool:
    return task.approval == "required"


def infer_type_from_text(text: str) -> TaskType:
    rules = load_policy_rules()
    type_inference = rules.get("type_inference") or {}
    for task_type, keywords in type_inference.items():
        if keywords and _keyword_pattern(keywords).search(text):
            return task_type
    return rules.get("default_type", "knowledge")


def infer_approval(task_type: TaskType, text: str) -> Approval:
    from .sandbox import text_matches_denied

    if default_approval_for_type(task_type) == "required":
        return "required"
    rules = load_policy_rules()
    keywords = (rules.get("approval") or {}).get("external_action_keywords", [])
    if keywords and _keyword_pattern(keywords).search(text):
        return "required"
    # Sandbox denied patterns (rm -rf, force-push, ...) always require approval
    if text_matches_denied(text):
        return "required"
    return "auto"


def task_blocked_by_policy(task: TaskFile, all_tasks: list[TaskFile]) -> str | None:
    if needs_approval_before_run(task.frontmatter):
        return "Task has approval: required — run `delegata approve <id>` first"
    if task.frontmatter.type == "code" and not task.frontmatter.repo:
        return "Code tasks require `repo` (absolute path)"
    return dependencies_satisfied(task, build_task_index(all_tasks))


def status_after_success(
    approval: Approval, task_type: TaskType | None = None
) -> TaskStatus:
    """Status a task should take after a successful run.

    Per policies/delegation.md: successful runs go to review unless policy marks
    the task safe for done (by default: auto-approved knowledge tasks).
    """
    # Hard invariant: ops output always stays in review, even if rules say done.
    if task_type == "ops":
        return "review"
    rules = load_policy_rules()
    done_rules = (rules.get("status_after_success") or {}).get("done", [])
    for rule in done_rules:
        if rule.get("type") == task_type and rule.get("approval", "auto") == approval:
            return "done"
    return "review"


def matches_auto_done(
    task: TaskFrontmatter,
    complexity: str | None = None,
    runtime: str | None = None,
) -> bool:
    """Whether a review task qualifies for automatic completion (daemon use).

    Hard safety invariants regardless of rules: never ops, never local-runtime code.
    """
    if task.type == "ops":
        return False
    if task.type == "code" and runtime == "local":
        return False

    rules = load_policy_rules()
    for rule in rules.get("auto_done", []):
        if rule.get("type") != task.type:
            continue
        if rule.get("approval", "auto") != task.approval:
            continue
        allowed_complexity = rule.get("complexity")
        if allowed_complexity and complexity not in allowed_complexity:
            continue
        allowed_runtime = rule.get("runtime")
        if allowed_runtime and runtime != allowed_runtime:
            continue
        return True
    return False
