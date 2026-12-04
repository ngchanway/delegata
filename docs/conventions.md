# Code Conventions

## Python Style

**Version**: 3.10+ (use modern type hints)

**Type Annotations**:
```python
from typing import Literal
from dataclasses import dataclass
from types import TypedDict

# Prefer builtins and | unions (3.10+)
def load(ids: list[str]) -> dict[str, str] | None:
    ...

# Prefer TypedDict for dict returns
class EngineResult(TypedDict):
    status: str
    summary: str

# Prefer dataclass for structured data
@dataclass
class TaskFrontmatter:
    id: str
    title: str
```

**Imports**:
```python
# Standard library
import os
import sys
from pathlib import Path

# Third-party
import click
import frontmatter
from anthropic import Anthropic

# Local
from .types import TaskFile, AgentProfile
from .paths import PATHS
```

## File Operations

**Always use pathlib.Path**:
```python
# Good
path = PATHS.work / f"{task_id}.md"
content = path.read_text(encoding="utf-8")
path.write_text(content, encoding="utf-8")

# Bad
with open(f"work/{task_id}.md", "r") as f:
    content = f.read()
```

**Frontmatter parsing**:
```python
import frontmatter

# Read
post = frontmatter.load(path)
title = post.metadata.get("title")
body = post.content

# Write
post = frontmatter.Post(body, **metadata_dict)
path.write_text(frontmatter.dumps(post))
```

## CLI Commands (Click)

```python
@click.command()
@click.argument("text", required=False)
@click.option("--task", help="Task ID")
@click.option("--dry-run", is_flag=True)
async def run(text: str | None, task: str | None, dry_run: bool):
    """Run next queued task or specific task."""
    # Implementation
```

**Error handling**:
```python
# Exit with code for automation
if not task:
    print("No task found", file=sys.stderr)
    sys.exit(1)

# Print errors to stderr
print(f"Error: {message}", file=sys.stderr)
```

## Engine Implementation

```python
from .base import BaseEngine, EngineResult
from ..types import TaskFile, AgentProfile

class YourEngine(BaseEngine):
    def __init__(self, max_retries: int = 3):
        self.max_retries = max_retries
    
    async def run(
        self,
        task: TaskFile,
        profile: AgentProfile,
        prompt: str,
        options: dict | None = None
    ) -> EngineResult:
        # Retry loop
        for attempt in range(self.max_retries):
            try:
                # Call API
                response = await self._call_api(prompt)
                
                return {
                    "status": "completed",
                    "summary": response.text,
                    "error": None,
                    "runId": f"run-{uuid.uuid4().hex[:8]}",
                    "agentId": f"agent-{profile.name}",
                    "tokens_input": response.usage.input_tokens,
                    "tokens_output": response.usage.output_tokens,
                    "tokens_total": response.usage.total_tokens,
                    "cost_usd": self._calculate_cost(...),
                    "model": profile.model
                }
            except TransientError as e:
                if attempt < self.max_retries - 1:
                    await asyncio.sleep(2 ** attempt)
                    continue
                raise
        
        # Failed after retries
        return {
            "status": "error",
            "summary": "",
            "error": str(last_error),
            ...
        }
```

## Testing

**Fixtures**:
```python
import pytest
from unittest.mock import Mock, patch

@pytest.fixture
def mock_task():
    frontmatter = TaskFrontmatter(
        id="test-task",
        title="Test",
        type="knowledge",
        status="queued",
        ...
    )
    return TaskFile(path="/tmp/test.md", frontmatter=frontmatter, body="Test body")
```

**Mocking**:
```python
# Environment variables
with patch.dict(os.environ, {"API_KEY": "test-key"}):
    result = function_under_test()

# API clients
with patch("module.Anthropic") as mock_client:
    mock_client.return_value.messages.create.return_value = mock_response
    result = await engine.run(...)
```

**Async tests**:
```python
@pytest.mark.asyncio
async def test_async_function():
    result = await some_async_function()
    assert result == expected
```

**Live model smoke (opt-in)**:

`tests/integration/test_live_models.py` is marked `@pytest.mark.live` and deselected by default (`addopts = -m 'not live'` in `pyproject.toml`). It never runs in normal `pytest` or CI.

To exercise each aliased default model ID against the real APIs (tiny prompt, low `max_tokens`):

```bash
export DELEGATA_LIVE_MODEL_SMOKE=1
# plus the keys for the engines you want to hit:
export ANTHROPIC_API_KEY=...   # Claude
export GEMINI_API_KEY=...      # Gemini
export OPENAI_API_KEY=...      # Codex
# optional Bedrock (needs CLAUDE_CODE_USE_BEDROCK=1 plus a real credential —
# AWS_BEARER_TOKEN_BEDROCK, AWS_ACCESS_KEY_ID, or AWS_PROFILE; region alone is not enough):
# export CLAUDE_CODE_USE_BEDROCK=1
# export AWS_BEARER_TOKEN_BEDROCK=...   # or AWS_ACCESS_KEY_ID / AWS_PROFILE

uv run python -m pytest -m live -o addopts= tests/integration/test_live_models.py -q
```

`-o addopts=` clears the default `-m 'not live'` deselection. Without `DELEGATA_LIVE_MODEL_SMOKE=1`, collected live tests still skip even with `-m live`.

## Error Messages

**User-facing** (clear, actionable):
```python
# Good
print("Task requires 'repo' field for code agent")
print("Run 'delegata approve <task-id>' first")

# Bad
print("Invalid task configuration")
print("Approval check failed")
```

**Log format** (structured):
```python
print(f"[Claude] Starting agent...")
print(f"  Model: {model}")
print(f"  Run ID: {run_id}")
```

## Naming Conventions

**Functions**: `snake_case`, verbs
```python
def load_agent_profile(name: str) -> AgentProfile:
def infer_type_from_text(text: str) -> TaskType:
def write_run_log(task: TaskFile, data: dict) -> Path:
```

**Classes**: `PascalCase`
```python
class ClaudeEngine(BaseEngine):
class TaskFrontmatter:
```

**Constants**: `UPPER_SNAKE_CASE`
```python
DEFAULT_AGENT_BY_TYPE = {...}
EXTERNAL_KEYWORDS = re.compile(...)
PRICING = {...}
```

**Files**: `snake_case.py`
```
cli.py, tasks.py, agents.py, policy.py
```

## Documentation

**Docstrings** (Google style):
```python
def calculate_cost(input_tokens: int, output_tokens: int) -> float:
    """
    Calculate cost in USD for token usage.

    Args:
        input_tokens: Number of input tokens
        output_tokens: Number of output tokens

    Returns:
        Cost in USD rounded to 6 decimals
    """
    return (input_tokens * INPUT_PRICE + output_tokens * OUTPUT_PRICE) / 1_000_000
```

**Inline comments** (rare, explain WHY not WHAT):
```python
# Bedrock uses different model ID format
model = bedrock_mapping.get(base_model, base_model)

# Wait with exponential backoff before retry
wait_time = min(2 ** attempt, 60)  # Cap at 60 seconds
```

## Anti-Patterns

**❌ Don't**:
```python
# Swallowing exceptions
try:
    result = do_something()
except:
    pass

# Unclear variable names
x = load_task()
data = process(data)

# Nested conditions
if condition:
    if other_condition:
        if yet_another:
            do_thing()

# String concatenation for paths
path = "work/" + task_id + ".md"
```

**✅ Do**:
```python
# Specific exception handling
try:
    result = do_something()
except ValueError as e:
    print(f"Invalid value: {e}", file=sys.stderr)
    return None

# Clear names
task = load_task_by_id(task_id)
result = execute_task_with_agent(task, agent)

# Early returns
if not condition:
    return
if not other_condition:
    return
do_thing()

# Path construction
path = PATHS.work / f"{task_id}.md"
```

## Performance

**Async operations**:
```python
# Good - truly async
result = await client.messages.create(...)

# Bad - blocking in async function
result = requests.get(url)  # Use httpx.AsyncClient instead
```

**File I/O**:
```python
# Good - read once
content = path.read_text()
lines = content.splitlines()

# Bad - multiple reads
with open(path) as f:
    line1 = f.readline()
with open(path) as f:
    all_lines = f.readlines()
```

## Consistency

- Match existing patterns in the module
- Keep functions <50 lines (extract helpers)
- One concern per function
- Avoid premature optimization
- Write self-documenting code (names > comments)
