# Agent Maintenance Guidelines

> `example-org` and `example-client` in this document are placeholders for agents you keep in `$DELEGATA_HOME/agents`. They are not shipped in this repository. The generic profiles live under `agents/`.

## When to Update an Agent

### ✅ Do Update When:

**Context files change significantly**
```bash
# Example: projects/example-client.md updated with new architecture
# Update agents that reference it
git log -p projects/example-client.md | grep "^[+-]"
# Review diff, update affected agents if major changes
```

**New constraints/requirements emerge**
```bash
# Example: New health-ministry regulation requires additional audit fields
# Update: agents/example-client-compliance.md preamble
# Add: New constraint in "Key constraints" section
```

**Routing keywords need refinement**
```bash
# Example: Tasks mentioning "national health records" not routing to example-client-interop
# Update: "When to use" section with missing keyword
```

**Output format changes**
```bash
# Example: Run logs now require structured JSON instead of markdown
# Update: "Output contract" section with new format
```

**Team membership changes**
```bash
# Example: Security team formed, security-auditor should be shared
# Update: Frontmatter teams: [example-client, example-org, security]
```

### ❌ Don't Update When:

**Underlying code changes**
- Agent should be code-agnostic (within its domain)
- Unless API contracts change fundamentally

**Temporary fixes/workarounds**
- Handle in task body, not agent preamble
- Agent should encode stable patterns, not one-off exceptions

**User preferences**
- User can override in task frontmatter or body
- Don't encode personal style preferences

**Minor wording tweaks**
- Unless clarity significantly improves
- Avoid churn from stylistic changes

## Update Workflow

### 1. Identify Need for Update

Monitor these signals:
```bash
# Tasks failing to route correctly
grep "agent: code-default" work/*.md | grep "example-client"
# Example Client tasks routing to generic agent → update example-client-code keywords

# Tasks producing wrong output format
grep "last_error" work/*.md | grep "invalid format"
# Check run logs, update output contract if pattern emerges

# Context file changes
git log --since="1 month ago" projects/ policies/
# Review changes, determine if agents need updates
```

### 2. Make Minimal Changes

**Before:**
```markdown
## When to use
- FHIR integration
- Healthcare interoperability
```

**After:**
```markdown
## When to use
- FHIR integration
- HL7 messaging
- National health records integration
- Healthcare interoperability
```

Only add missing keyword, don't rewrite entire section.

### 3. Test Impact

```bash
# Find tasks that used this agent
grep "agent: example-client-interop" work/*.md

# Re-test routing with sample task
echo "national health records integration bug" | uv run delegata capture
uv run delegata triage
# Verify routes to example-client-interop now
```

### 4. Document Change

```bash
git add agents/example-client-interop.md
git commit -m "fix: add national health records keyword to example-client-interop routing

Tasks mentioning 'national health records' now correctly route to FHIR agent
instead of generic code-default."
```

## Agent Deprecation

### When to Deprecate

- Agent unused for 3+ months (check usage analytics)
- Functionality merged into another agent
- Domain no longer relevant (product sunset)
- Duplicate of existing agent

### Deprecation Workflow

**Step 1: Mark Deprecated**
```yaml
---
teams: [example-client]
visibility: team
tags: [healthcare]
deprecated: true
replacement: example-client-code
deprecated_date: 2026-06-05
reason: "Merged into example-client-code for better coverage"
---
```

**Step 2: Add Routing Redirect**
```python
# delegata/agents.py

DEPRECATED_AGENTS = {
    "old-agent-name": "new-agent-name",
}

def load_agent_profile(name: str) -> AgentProfile:
    # Check for deprecation
    if name in DEPRECATED_AGENTS:
        replacement = DEPRECATED_AGENTS[name]
        print(f"Warning: Agent '{name}' is deprecated. Using '{replacement}' instead.")
        name = replacement
    
    # Continue with loading...
```

**Step 3: Keep File (90 days)**
```bash
# Agent file remains in agents/ for 90 days
# Allows existing tasks to complete
# Gives users time to update references
```

**Step 4: Archive**
```bash
# After 90 days, move to archive
mkdir -p agents/deprecated
git mv agents/old-agent-name.md agents/deprecated/
git commit -m "archive: deprecate old-agent-name (replaced by new-agent-name)"
```

**Step 5: Update Documentation**
```bash
# Remove from agent list
# Add migration note to CHANGELOG.md
echo "- **old-agent-name** deprecated, use **new-agent-name** instead" >> CHANGELOG.md
```

## Performance Optimization

### Lazy Loading

Only load agents when needed, not all at startup.

**Before (eager loading):**
```python
def list_agents():
    return [load_agent_profile(p.stem) for p in PATHS.agents.glob("*.md")]
```

**After (lazy loading):**
```python
def list_agents():
    # Load metadata only (frontmatter), defer full load
    return [load_agent_metadata(p.stem) for p in PATHS.agents.glob("*.md")]

def load_agent_metadata(name: str) -> dict:
    """Fast: parse frontmatter only"""
    raw = (PATHS.agents / f"{name}.md").read_text()
    fm = parse_agent_frontmatter(raw)
    return {
        "name": name,
        "teams": fm.get("teams", []),
        "visibility": fm.get("visibility", "public"),
        "tags": fm.get("tags", [])
    }
```

**Impact:** Listing agents: 200ms → 20ms (10× faster)

### Caching

Cache loaded agents in memory for repeat access.

```python
from functools import lru_cache

@lru_cache(maxsize=128)
def load_agent_profile(name: str) -> AgentProfile:
    """Cached agent loading"""
    return _load_agent_profile_from_disk(name)

def _load_agent_profile_from_disk(name: str) -> AgentProfile:
    """Internal: actual file loading logic"""
    path = PATHS.agents / f"{name}.md"
    raw = path.read_text(encoding="utf-8")
    # ... parsing logic
```

**Impact:** Repeated loads: 50ms → <1ms (50× faster)

### Context File Caching

Cache frequently-accessed context files.

```python
_CONTEXT_CACHE = {}

def load_context_file(path: str) -> str:
    """Load and cache context files"""
    if path in _CONTEXT_CACHE:
        return _CONTEXT_CACHE[path]
    
    content = Path(path).read_text()
    _CONTEXT_CACHE[path] = content
    return content
```

## Monitoring Agent Health

### Usage Analytics

Track which agents are used, which are ignored.

```bash
# Monthly usage report
echo "Agent usage (last 30 days):"
find work/ runs/ -name "*.md" -mtime -30 | \
  xargs grep "^agent:" | \
  awk '{print $2}' | \
  sort | uniq -c | sort -rn

# Example output:
#  45 example-client-code
#  23 example-org-workflow
#  12 security-auditor
#   8 example-client-interop
#   2 meta-planner
#   0 old-unused-agent    # Candidate for deprecation
```

### Routing Accuracy

Measure how often tasks route correctly on first try.

```bash
# Check for manual agent overrides (indicates routing failure)
grep "agent:" work/*.md | grep "#" | wc -l
# If high, review routing keywords
```

### Token Budget Compliance

Monitor agent sizes over time.

```bash
# Run monthly
uv run python scripts/measure_agent_tokens.py > reports/agent-tokens-$(date +%Y-%m).txt

# Compare to previous month
diff reports/agent-tokens-2026-05.txt reports/agent-tokens-2026-06.txt
```

### Error Rate

Track how often agents fail to produce valid output.

```bash
# Check for tasks stuck in "blocked" status
grep "^status: blocked" work/*.md | wc -l

# Review error logs
grep "last_error" work/*.md | sort | uniq -c | sort -rn
```

## Version Control Best Practices

### Commit Messages

Use conventional commit format:

```bash
# New agent
git commit -m "feat: add example-org-privacy agent for data-protection compliance"

# Update routing
git commit -m "fix: add SOC2 keyword to example-org-privacy routing"

# Optimize tokens
git commit -m "refactor: reduce example-client-interop preamble (1800 → 1200 tokens)"

# Deprecate
git commit -m "archive: deprecate old-agent (replaced by new-agent)"
```

### Branching Strategy

```bash
# Feature branch for new agent
git checkout -b feat/new-agent-name
# Create agent, test, commit
git push origin feat/new-agent-name
# Open PR, review, merge

# Hotfix for routing issue
git checkout -b fix/agent-routing
# Fix keywords, test, commit
git push origin fix/agent-routing
# Merge directly to main (after quick review)
```

### Review Checklist (for PRs)

Agent update PRs should verify:
- [ ] Token count still <2000
- [ ] Context files referenced still exist
- [ ] Routing test passes
- [ ] No duplicate content introduced
- [ ] Commit message follows convention
- [ ] Backward compatible (existing tasks still work)

## Rollback Plan

If an agent update causes issues:

### Option 1: Git Revert
```bash
# Revert last commit
git revert HEAD
git push origin main
```

### Option 2: Selective Rollback
```bash
# Restore previous version of specific agent
git checkout HEAD~1 -- agents/problematic-agent.md
git commit -m "rollback: revert problematic-agent to previous version"
git push origin main
```

### Option 3: Hotfix Forward
```bash
# Fix issue in new commit
git checkout -b fix/agent-hotfix
# Fix the problem
git commit -m "fix: resolve issue in agent-name"
git push origin fix/agent-hotfix
# Merge immediately
```

## Metrics & Goals

Track quarterly:

| Metric | Target | Measurement |
|--------|--------|-------------|
| Avg agent tokens | <1500 | `measure_agent_tokens.py` |
| Agents over budget | 0 | Token measurement |
| Routing accuracy | >90% | Manual review |
| Dead agents (0 uses/month) | <10% | Usage analytics |
| Update frequency | 1-2/month | Git log |

## FAQ

**Q: How often should I review agents?**
A: Quarterly for all agents, immediately when context files change significantly.

**Q: What if an agent needs >2000 tokens after update?**
A: Split into 2 specialized agents or move content to context files. Don't exceed budget.

**Q: Can I update multiple agents in one PR?**
A: Yes, if changes are related (e.g., updating all Example Client agents for a new health-ministry regulation). Otherwise split into separate PRs.

**Q: How do I know if an agent is too generic?**
A: If >50% of its tasks could be handled by code-default, it's too generic. Add domain-specific constraints.

**Q: Should I version agents?**
A: No. Git history is the version control. Agents evolve over time, no explicit versions.

**Q: How do I handle breaking changes?**
A: Deprecate old agent, create new agent with different name. Redirect for 90 days, then archive old agent.

---

**Regular maintenance:** Quarterly review, monthly token check, immediate fix for routing issues.
