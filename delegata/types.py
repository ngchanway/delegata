from dataclasses import dataclass, field
from typing import Any, Literal

TaskType = Literal["code", "knowledge", "ops"]
TaskStatus = Literal["inbox", "queued", "running", "review", "done", "blocked"]
Approval = Literal["required", "auto"]
Priority = Literal["low", "normal", "high"]
# Layer B critic outcome recorded on the task after a successful worker run.
# Absent/None means critic was not required (or the task predates the field).
# pending: awaiting Layer B; grading: claimed by a worker/daemon for an in-flight
# critic call (prevents double-grading); passed/failed/unavailable: terminal.
CriticVerdict = Literal["pending", "grading", "passed", "failed", "unavailable"]
# advisory: text-in/text-out LLM call (default); local: tool-capable agent
# executing in task.repo; cloud: remote agent with repo context
RuntimeKind = Literal["advisory", "local", "cloud"]


@dataclass
class TaskFrontmatter:
    id: str
    title: str
    type: TaskType
    status: TaskStatus
    priority: Priority
    agent: str
    approval: Approval
    created: str
    # Sticky gate: once a task has been ``approval: required`` (policy or
    # explicit frontmatter), survives Approve so Reject can restore required.
    # Absent in older task files; treated as False.
    gated: bool = False
    project: str | None = None
    repo: str | None = None
    org: str | None = None  # Organization slug, for example example-org
    last_run: str | None = None
    last_error: str | None = None
    depends_on: list[str] = field(default_factory=list)
    investor_visible: bool = False  # Tag for Series A/B diligence materials
    trello_card_id: str | None = None  # Link to Trello card
    trello_card_url: str | None = None
    integrations: list[str] = field(
        default_factory=list
    )  # Adapters to run after success
    # Ephemeral specialist spec (role/preamble/runtime/output_contract) when
    # the clone spawns a one-off worker instead of a named agents/ profile.
    ephemeral_spec: dict[str, Any] | None = None
    # Outcome contract: pass/fail criteria agreed before a spawn runs.
    acceptance: list[str] = field(default_factory=list)
    # Layer B critic outcome. Set to pending when a successful run must wait
    # for the critic; passed/failed/unavailable after evaluation.
    critic_verdict: CriticVerdict | None = None


@dataclass
class TaskFile:
    path: str
    frontmatter: TaskFrontmatter
    body: str


@dataclass
class AgentProfile:
    name: str
    role: str
    when_to_use: str
    preamble: str
    runtime: RuntimeKind
    model: str
    engine: str
    output_contract: str
    raw: str
    cwd: str | None = None
    repos: list[str] | None = None
    teams: list[str] = field(default_factory=list)
    visibility: Literal["public", "team", "private"] = "public"
    tags: list[str] = field(default_factory=list)
