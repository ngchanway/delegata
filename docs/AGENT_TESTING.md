# Agent Testing Guidelines

> `example-org` and `example-client` in this document are placeholders for agents you keep in `$DELEGATA_HOME/agents`. They are not shipped in this repository. The generic profiles live under `agents/`.

## Unit Tests

### Test Template

```python
# tests/test_agents.py

def test_new_agent_routing():
    """Verify keywords route to new agent"""
    text = "Sample task with trigger keywords"
    project = "project-name"
    
    agent = infer_agent_from_context(text, text, project)
    assert agent == "new-agent-name"

def test_new_agent_team_access():
    """Verify team access control"""
    profile = load_agent_profile("new-agent-name")
    
    # Team member has access
    assert user_can_access_agent(profile, user_teams=["team-name"])
    
    # Non-member denied
    assert not user_can_access_agent(profile, user_teams=["other-team"])
    
    # Public agents accessible to all
    # (skip this test if agent is team-scoped)

def test_new_agent_profile_loads():
    """Verify agent profile loads without errors"""
    profile = load_agent_profile("new-agent-name")
    
    assert profile.name == "new-agent-name"
    assert profile.role  # Not empty
    assert profile.preamble  # Not empty
    assert profile.engine in ["claude", "antigravity", "codex"]
    assert profile.runtime in ["local", "cloud"]
    assert profile.model  # Not empty

def test_new_agent_context_files_exist():
    """Verify referenced context files exist"""
    profile = load_agent_profile("new-agent-name")
    
    # Extract context file references from preamble
    # Example: "See projects/example-client.md" → check projects/example-client.md exists
    import re
    from pathlib import Path
    
    context_refs = re.findall(r'(?:projects|policies|examples)/[\w/-]+\.md', profile.preamble)
    
    for ref in context_refs:
        path = Path(ref)
        assert path.exists(), f"Context file {ref} referenced but not found"

def test_new_agent_token_budget():
    """Verify agent stays within token budget"""
    import tiktoken
    from pathlib import Path
    
    enc = tiktoken.encoding_for_model("gpt-4")
    agent_path = Path(f"agents/new-agent-name.md")
    content = agent_path.read_text()
    tokens = len(enc.encode(content))
    
    assert tokens < 2000, f"Agent exceeds token budget: {tokens} tokens"
```

## Integration Tests

### Bash Script

```bash
#!/bin/bash
# tests/integration/test_new_agent.sh

set -e

echo "Testing: new-agent-name"

# Setup team access (if needed)
export DELEGATA_USER_TEAMS="team-name"

# Create test task
echo "Creating test task..."
TASK_ID=$(echo "Test task with keywords for new-agent-name" | uv run delegata capture | grep -o '[0-9-]*-test-task')

if [ -z "$TASK_ID" ]; then
    echo "FAIL: Could not create task"
    exit 1
fi

# Triage (should route to new agent)
echo "Triaging task..."
uv run delegata triage

# Verify routing
AGENT=$(uv run delegata status | grep "$TASK_ID" | awk '{print $4}')
if [ "$AGENT" != "new-agent-name" ]; then
    echo "FAIL: Expected new-agent-name, got $AGENT"
    rm "work/$TASK_ID.md"
    exit 1
fi
echo "✓ Routing correct: $AGENT"

# Dry run (check prompt builds)
echo "Testing dry run..."
uv run delegata run --dry-run --task "$TASK_ID"
if [ $? -ne 0 ]; then
    echo "FAIL: Dry run failed"
    rm "work/$TASK_ID.md"
    exit 1
fi
echo "✓ Dry run successful"

# Clean up
rm "work/$TASK_ID.md"

echo "✅ PASS: new-agent-name integration test"
```

### Python Integration Test

```python
# tests/integration/test_agent_execution.py

import subprocess
import tempfile
from pathlib import Path

def test_new_agent_execution():
    """Full end-to-end test: capture → triage → dry-run"""
    
    # Create test task
    result = subprocess.run(
        ["uv", "run", "delegata", "capture"],
        input="Test task with keywords\n",
        capture_output=True,
        text=True
    )
    assert result.returncode == 0
    
    # Extract task ID from output
    task_id = extract_task_id(result.stdout)
    assert task_id
    
    # Triage
    result = subprocess.run(
        ["uv", "run", "delegata", "triage"],
        capture_output=True,
        text=True
    )
    assert result.returncode == 0
    
    # Verify routing
    task_file = Path(f"work/{task_id}.md")
    assert task_file.exists()
    
    content = task_file.read_text()
    assert "agent: new-agent-name" in content
    
    # Dry run
    result = subprocess.run(
        ["uv", "run", "delegata", "run", "--dry-run", "--task", task_id],
        capture_output=True,
        text=True
    )
    assert result.returncode == 0
    
    # Clean up
    task_file.unlink()

def extract_task_id(output: str) -> str:
    """Extract task ID from delegata capture output"""
    import re
    match = re.search(r'(\d{4}-\d{2}-\d{2}-[\w-]+)', output)
    return match.group(1) if match else ""
```

## Token Measurement

### Script

```python
# scripts/measure_agent_tokens.py

import tiktoken
from pathlib import Path
from typing import Dict

def measure_agent(agent_path: Path) -> Dict:
    """Measure token count for an agent file"""
    enc = tiktoken.encoding_for_model("gpt-4")
    content = agent_path.read_text()
    tokens = len(enc.encode(content))
    
    return {
        "agent": agent_path.stem,
        "tokens": tokens,
        "words": len(content.split()),
        "status": "✅" if tokens < 2000 else "⚠️  OVER BUDGET"
    }

def main():
    agents_dir = Path("agents")
    results = [measure_agent(p) for p in agents_dir.glob("*.md") if p.stem != "TEMPLATE"]
    
    # Sort by token count (descending)
    results.sort(key=lambda x: x["tokens"], reverse=True)
    
    # Print table
    print(f"{'Agent':<35} {'Tokens':>8} {'Words':>8} {'Status'}")
    print("-" * 65)
    for r in results:
        print(f"{r['agent']:<35} {r['tokens']:>8} {r['words']:>8} {r['status']}")
    
    # Summary
    total = len(results)
    avg_tokens = sum(r["tokens"] for r in results) / total
    over_budget = sum(1 for r in results if r["tokens"] > 2000)
    
    print("\n" + "=" * 65)
    print(f"Total agents: {total}")
    print(f"Average tokens: {avg_tokens:.0f}")
    print(f"Over budget (>2000): {over_budget}")
    print(f"Budget compliance: {(total - over_budget) / total * 100:.1f}%")

if __name__ == "__main__":
    main()
```

### Usage

```bash
# Measure all agents
uv run python scripts/measure_agent_tokens.py

# Example output:
# Agent                               Tokens    Words Status
# -----------------------------------------------------------------
# example-org-workflow              1847      1240   ✅
# example-client-interop                     1623      1089   ✅
# security-auditor                   1456       978   ✅
# code-default                       2134      1432   ⚠️  OVER BUDGET
# 
# =================================================================
# Total agents: 18
# Average tokens: 1567
# Over budget (>2000): 1
# Budget compliance: 94.4%
```

## Manual Testing Checklist

### Before Committing

- [ ] **Routing test:** Create sample task, verify it routes to your agent
  ```bash
  echo "Sample task with keywords" | uv run delegata capture
  uv run delegata triage
  uv run delegata status | grep "your-agent-name"
  ```

- [ ] **Dry run test:** Verify prompt builds correctly
  ```bash
  uv run delegata run --dry-run --task <task-id>
  ```

- [ ] **Token count:** Verify <2000 tokens
  ```bash
  uv run python scripts/measure_agent_tokens.py | grep "your-agent-name"
  ```

- [ ] **Context files:** Verify all referenced files exist
  ```bash
  # Extract refs from agent file, check they exist
  grep -o 'projects/[^)]*\.md' agents/your-agent.md | xargs ls
  ```

- [ ] **Team access:** Test with correct and incorrect team membership
  ```bash
  export DELEGATA_USER_TEAMS="correct-team"
  uv run delegata agents | grep "your-agent-name"  # Should appear
  
  export DELEGATA_USER_TEAMS="wrong-team"
  uv run delegata agents | grep "your-agent-name"  # Should NOT appear
  ```

- [ ] **Live execution:** Run real task, verify output
  ```bash
  uv run delegata run --task <task-id>
  # Check runs/<timestamp>.md for output
  ```

### After PR Merged

- [ ] **Smoke test:** Verify agent appears in production
  ```bash
  uv run delegata agents | grep "your-agent-name"
  ```

- [ ] **Monitoring:** Check agent usage over first week
  ```bash
  grep "agent: your-agent-name" work/*.md | wc -l
  ```

## CI/CD Integration

### GitHub Actions Workflow

```yaml
# .github/workflows/test-agents.yml

name: Test Agents

on: [pull_request]

jobs:
  test-agents:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v3
      
      - name: Setup Python
        uses: actions/setup-python@v4
        with:
          python-version: '3.12'
      
      - name: Install dependencies
        run: |
          pip install uv
          uv sync
      
      - name: Run unit tests
        run: uv run pytest tests/test_agents.py -v
      
      - name: Check token budgets
        run: |
          uv run python scripts/measure_agent_tokens.py
          # Fail if any agent >2000 tokens
          uv run python scripts/measure_agent_tokens.py | grep "⚠️" && exit 1 || exit 0
      
      - name: Validate agent files
        run: |
          # Check all agents have required sections
          for agent in agents/*.md; do
            grep -q "## Role" "$agent" || exit 1
            grep -q "## When to use" "$agent" || exit 1
            grep -q "## System preamble" "$agent" || exit 1
            grep -q "## Runtime" "$agent" || exit 1
          done
```

## Performance Benchmarks

Track these metrics:

| Metric | Target | How to Measure |
|--------|--------|----------------|
| Routing accuracy | >90% | Manual review of 50 tasks |
| Token budget compliance | 100% | `measure_agent_tokens.py` |
| Agent load time | <50ms | Time `load_agent_profile()` |
| Prompt build time | <100ms | Time full prompt assembly |

---

**Run tests:** Before every commit, after every agent update.  
**CI enforcement:** Token budget checks in PR pipeline.
