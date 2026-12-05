"""Shared fixtures for the Delegata test suite.

Provides:
- Hermetic credential isolation (no OS keyring, no real API keys from the shell)
- Temporary data directories (inbox/work/runs/agents/projects/policies)
- Reusable mock task and agent profile fixtures
"""

import delegata.config as config_mod
import pytest
from delegata.paths import PATHS
from delegata.types import (
    AgentProfile,
    Approval,
    Priority,
    RuntimeKind,
    TaskFile,
    TaskFrontmatter,
    TaskStatus,
    TaskType,
)

# Env vars that would leak real credentials or user config into tests
_ISOLATED_ENV_VARS = [
    "GEMINI_API_KEY",
    "ANTIGRAVITY_API_KEY",
    "ANTHROPIC_API_KEY",
    "OPENAI_API_KEY",
    "AWS_BEARER_TOKEN_BEDROCK",
    "AWS_REGION",
    "CLAUDE_CODE_USE_BEDROCK",
    "DELEGATA_USER_TEAMS",
    "DELEGATA_ENGINE_PREFERENCE",
    "DELEGATA_ENGINE_EXCLUDE",
    "DELEGATA_LOCAL_RUNNER",
    "TELEGRAM_BOT_TOKEN",
    "DELEGATA_TELEGRAM_ALLOWLIST",
    "DELEGATA_TELEGRAM_TIMEZONE",
    "DELEGATA_TELEGRAM_BRIEFING_TIME",
    "DELEGATA_TELEGRAM_QUIET_START",
    "DELEGATA_TELEGRAM_QUIET_END",
    "DELEGATA_TELEGRAM_BRIEFING",
    "DELEGATA_TELEGRAM_MODEL_FALLBACK",
    "DELEGATA_TELEGRAM_CONFIDENTIAL",
    "DELEGATA_WHISPER_BIN",
    "DELEGATA_WHISPER_MODEL",
]


@pytest.fixture(autouse=True)
def isolated_home(tmp_path, monkeypatch):
    """Point DELEGATA_HOME at a temp directory so tests never touch a real home."""
    home = tmp_path / "delegata-home"
    home.mkdir()
    monkeypatch.setenv("DELEGATA_HOME", str(home))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    PATHS.rebind()
    return home


@pytest.fixture(autouse=True)
def isolated_credentials(monkeypatch):
    """Make credential resolution hermetic: disable keyring, clear API env vars."""
    monkeypatch.setattr(config_mod, "_keyring_available", False)
    monkeypatch.setattr(config_mod, "_keyring", None)
    for var in _ISOLATED_ENV_VARS:
        monkeypatch.delenv(var, raising=False)
    yield


@pytest.fixture
def tmp_paths(tmp_path, monkeypatch):
    """Redirect all Delegata data directories to a temporary tree."""
    for name in (
        "inbox",
        "work",
        "projects",
        "agents",
        "policies",
        "runs",
        "memory",
        "skills",
        "sessions",
        "traces",
        "evals",
        "improvements",
    ):
        directory = tmp_path / name
        directory.mkdir()
        monkeypatch.setattr(PATHS, name, directory)
    monkeypatch.setattr(
        PATHS, "delegation_policy", tmp_path / "policies" / "delegation.md"
    )
    return tmp_path


@pytest.fixture
def tmp_work_dir(tmp_paths):
    """Convenience alias for the temporary work/ directory."""
    return tmp_paths / "work"


def require[T](value: T | None) -> T:
    """Assert a lookup returned something and narrow ``T | None`` to ``T``.

    A ``None`` here fails the test with a clear message instead of an
    ``AttributeError`` on the next attribute access.
    """
    assert value is not None, "expected a value, got None"
    return value


def make_task(
    task_id: str = "2026-01-01-test-task",
    title: str = "Test Task",
    task_type: TaskType = "knowledge",
    status: TaskStatus = "queued",
    priority: Priority = "normal",
    agent: str = "research-default",
    approval: Approval = "auto",
    body: str = "Test task body",
    **kwargs,
) -> TaskFile:
    fm = TaskFrontmatter(
        id=task_id,
        title=title,
        type=task_type,
        status=status,
        priority=priority,
        agent=agent,
        approval=approval,
        created="2026-01-01",
        **kwargs,
    )
    return TaskFile(path=f"/tmp/{task_id}.md", frontmatter=fm, body=body)


def make_profile(
    name: str = "test-agent",
    engine: str = "claude",
    model: str = "composer-2",
    runtime: RuntimeKind = "advisory",
    **kwargs,
) -> AgentProfile:
    return AgentProfile(
        name=name,
        role="Test agent",
        when_to_use="For testing",
        preamble="You are a test agent.",
        runtime=runtime,
        model=model,
        engine=engine,
        output_contract="Return test results.",
        raw="",
        **kwargs,
    )


@pytest.fixture
def mock_task() -> TaskFile:
    return make_task()


@pytest.fixture
def mock_profile() -> AgentProfile:
    return make_profile()


SAMPLE_AGENT_MD = """\
## Role

Research agent for testing.

## When to use

- `type: knowledge`

## System preamble

You are a research assistant.

## Runtime

```yaml
runtime: advisory
model: composer-2
engine: claude
```

## Output contract

Return a summary.
"""


@pytest.fixture
def sample_agent(tmp_paths):
    """Write a minimal research-default agent profile into the tmp agents dir."""
    path = tmp_paths / "agents" / "research-default.md"
    path.write_text(SAMPLE_AGENT_MD, encoding="utf-8")
    return "research-default"
