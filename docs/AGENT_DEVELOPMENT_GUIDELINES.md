# Agent Development Guidelines

> `example-org` and `example-client` in this document are placeholders for agents you keep in `$DELEGATA_HOME/agents`. They are not shipped in this repository. The generic profiles live under `agents/`.

**⚡ Token-Efficient Documentation Structure**

This guide has been split into focused documents for minimal context loading. Load only what you need:

## Quick Reference (Start Here)

**[AGENT_GUIDELINES_QUICKSTART.md](AGENT_GUIDELINES_QUICKSTART.md)** (~500 tokens)
- Token budgets and core principles
- 7-step creation workflow  
- Quality checklist
- Token efficiency techniques

**[AGENT_TEMPLATE.md](AGENT_TEMPLATE.md)** (~300 tokens)
- Copy-paste ready agent structure
- Commented instructions
- All required sections

**Typical workflow: 500 + 300 = 800 tokens** (vs 8500 for full guide)

## On-Demand Reference

Load these only when needed:

**[AGENT_ANTIPATTERNS.md](AGENT_ANTIPATTERNS.md)** (~1000 tokens)
- 5 common mistakes with fixes
- Red flag checklist
- When to use: During creation, PR reviews, refactoring

**[AGENT_TESTING.md](AGENT_TESTING.md)** (~800 tokens)
- Unit test templates
- Integration tests
- Token measurement script
- When to use: Testing phase, CI/CD setup

**[AGENT_MAINTENANCE.md](AGENT_MAINTENANCE.md)** (~500 tokens)
- Update guidelines
- Deprecation workflow
- Performance optimization
- When to use: Updating existing agents, monitoring

---

## Legacy Content (Archived)

The sections below are the original monolithic guide. **Use the split documents above instead** for token efficiency.

<details>
<summary>Click to expand original content (deprecated)</summary>

## Core Principles

1. **Conciseness over completeness** - Say what matters, skip the obvious
2. **Context-aware** - Reference CLAUDE.md and project files instead of duplicating
3. **Single responsibility** - One agent, one clear purpose
4. **Testable** - Every agent should have verifiable success criteria
5. **Evolvable** - Easy to update as requirements change

## Token Budget Guidelines

### Target Sizes
- **Role section:** 50-150 words (1-2 sentences)
- **When to use:** 50-100 words (bullet points preferred)
- **System preamble:** 200-800 words (core instructions only)
- **Output contract:** 50-150 words (format specification)
- **Total agent file:** <2000 tokens (~1500 words)

### Token Efficiency Techniques

#### ❌ Avoid: Redundant Context
```markdown
## System preamble

You are a healthcare compliance expert working on the Example Client EHR platform. 
Example Client is a multi-tenant SaaS platform used in Country A and Country B. 
The platform handles patient records and must comply with health ministry guidelines.
You need to ensure all code changes meet regulatory requirements...

[Another 500 words of background that's already in projects/example-client.md]
```

#### ✅ Do: Reference Context Files
```markdown
## System preamble

Healthcare compliance reviewer for Example Client (context: projects/example-client.md).

Your role:
- Review code changes against health-ministry and data-protection requirements
- Flag patient data handling issues
- Suggest compliant alternatives

Refer to policies/healthcare-compliance.md for detailed regulations.
```

**Savings:** ~400 tokens (60% reduction)

#### ❌ Avoid: Generic Instructions
```markdown
## System preamble

You are an expert software engineer. You write clean, maintainable code.
You follow best practices. You test your code thoroughly.
You document your changes. You handle edge cases.
You write descriptive commit messages...

[Another 300 words of generic advice]
```

#### ✅ Do: Specific Behavioral Directives
```markdown
## System preamble

Code changes for Example Client NestJS codebase.

Required behaviors:
- Maintain multi-tenant isolation (never query across tenants)
- Add audit logs for patient data mutations
- Use existing Prisma models (no schema changes without approval)

See agents/code-default.md for general coding standards.
```

**Savings:** ~200 tokens (50% reduction)

#### ❌ Avoid: Repetitive Examples
```markdown
## System preamble

Example 1: [10 lines of code]
Example 2: [10 lines of code]
Example 3: [10 lines of code]
Example 4: [10 lines of code]
```

#### ✅ Do: Single Reference Example + Pattern
```markdown
## System preamble

Audit log pattern:
```typescript
await auditLog.create({ userId, action: 'PATIENT_UPDATE', metadata })
```

Apply to all patient data mutations (see examples/audit-log-patterns.ts).
```

**Savings:** ~150 tokens (60% reduction)

## Agent File Structure

### Required Sections

```markdown
---
teams: [team-name]          # Optional: team access control
visibility: team|public     # Optional: defaults to public
tags: [keyword1, keyword2]  # Optional: categorization
---

# agent-name

## Role

[1-2 sentences: Who is this agent? What domain?]

## When to use

[Bullet list: Specific triggers/keywords that should route to this agent]
- keyword/phrase match
- project context match
- task type match

## System preamble

[Core instructions: What to do, how to do it, constraints]

### Context files
- path/to/context1.md - purpose
- path/to/context2.md - purpose

### Key constraints
- Constraint 1
- Constraint 2

### Output requirements
- Requirement 1
- Requirement 2

## Runtime

```yaml
runtime: local|cloud
cwd: ${task.repo}|${DELEGATA_ROOT}|/absolute/path
model: claude-sonnet-4
engine: claude|antigravity|codex
```

## Output contract

[1-2 sentences: What format/structure should the output have?]
```

### Optional Sections

Add these only when truly needed:
- **Examples** - For complex/unusual patterns only (1-2 max)
- **Background** - Only if context files don't cover it
- **Troubleshooting** - Common failure modes (rare)

## Quality Checklist

Before submitting a new agent, verify:

### 1. Clarity
- [ ] Role is clear in 1-2 sentences
- [ ] "When to use" has 3-5 specific triggers
- [ ] Instructions are actionable (no vague "best practices")
- [ ] Technical terms are defined or linked

### 2. Token Efficiency
- [ ] Total file <2000 tokens (~1500 words)
- [ ] No duplicate content from CLAUDE.md or project files
- [ ] References context files instead of repeating
- [ ] Examples are minimal (1-2 max, <10 lines each)
- [ ] No generic software engineering advice

### 3. Correctness
- [ ] Runtime config is valid (cwd resolves correctly)
- [ ] Engine is available (claude|antigravity|codex)
- [ ] Model exists and is appropriate for task
- [ ] Context file references exist and are current

### 4. Testability
- [ ] Clear success criteria in output contract
- [ ] Sample task can be created to test routing
- [ ] Expected output format is verifiable
- [ ] Failure modes are defined

### 5. Team Scoping (if applicable)
- [ ] Team metadata matches org structure
- [ ] Visibility is appropriate (team vs public)
- [ ] Tags are relevant and consistent with existing agents
- [ ] No sensitive info in public agents

## Agent Creation Workflow

### Step 1: Define Scope
```bash
# Answer these questions first:
# 1. What specific problem does this agent solve?
# 2. Is there an existing agent that could be extended instead?
# 3. What keywords/contexts should route to this agent?
# 4. Who needs access (team-scoped or public)?
```

### Step 2: Create Agent File
```bash
# Use template
cp agents/TEMPLATE.md agents/new-agent-name.md

# Edit sections
# - Keep role to 1-2 sentences
# - List 3-5 "when to use" triggers
# - Write minimal preamble (<800 words)
# - Reference context files liberally
```

### Step 3: Add Context Files (if needed)
```bash
# Create project-specific context ONLY if:
# - Not already covered in existing project files
# - Reusable across multiple tasks (not one-off)
# - Stable over time (not changing weekly)

# Add to projects/ directory
echo "# Project Context" > projects/new-project.md
```

### Step 4: Test Routing
```bash
# Create test task
echo "Sample task with keywords" | uv run delegata capture
uv run delegata triage

# Verify it routes to your agent
uv run delegata status | grep "agent: new-agent-name"
```

### Step 5: Dry Run
```bash
# Test execution without running engine
uv run delegata run --dry-run --task <task-id>

# Verify:
# - Prompt builds correctly
# - Context files load
# - No token overflow (check prompt size)
```

### Step 6: Live Test
```bash
# Run with real engine
uv run delegata run --task <task-id>

# Review output:
# - Matches output contract?
# - Completes task successfully?
# - No hallucinations or off-topic content?
```

### Step 7: Document & Commit
```bash
# Update agent registry (if needed)
# Add test case to tests/test_agents.py

git add agents/new-agent-name.md
git commit -m "feat: add [agent-name] agent for [purpose]

- Routes on: [keywords]
- Team: [team-name] (if team-scoped)
- Tested with: [task example]"
```

## Agent Template

```markdown
---
teams: []                    # Empty = public, or [team-name] for team-scoped
visibility: public           # public | team | private
tags: []                     # [keyword1, keyword2] for discovery
---

# agent-name

## Role

[1-2 sentences describing this agent's identity and domain expertise]

## When to use

This agent handles tasks involving:
- Keyword/phrase 1
- Keyword/phrase 2
- Keyword/phrase 3
- Project context: [project-name]

## System preamble

[Core behavioral instructions - what to do and how to do it]

### Context files
- path/to/relevant/context.md - brief description of what it contains

### Key constraints
- Constraint 1 (specific technical requirement)
- Constraint 2 (domain-specific rule)
- Constraint 3 (output format requirement)

### Anti-patterns
- What NOT to do
- Common mistakes to avoid

## Runtime

```yaml
runtime: local              # local | cloud
cwd: ${task.repo}           # ${task.repo} | ${DELEGATA_ROOT} | /absolute/path
model: claude-sonnet-4      # claude-sonnet-4 | claude-opus-4 | etc
engine: claude              # claude | antigravity | codex
```

## Output contract

[1-2 sentences describing expected output format and structure]

Example: "Output should be a markdown file with sections: Analysis, Recommendations, Next Steps. Include specific file paths and line numbers for all findings."
```

## Common Anti-Patterns

### 1. The Encyclopedia Agent
**Problem:** Tries to cover too much domain knowledge in preamble
```markdown
## System preamble
Healthcare regulations include: [20 paragraphs of health ministry guidelines]
National data-protection requirements state: [15 paragraphs of privacy law]
Multi-tenant architecture means: [10 paragraphs of technical details]
```

**Fix:** Reference policy files
```markdown
## System preamble
Healthcare compliance reviewer (see policies/health-ministry-guidelines.md, policies/data-protection.md).
Focus: flag violations, suggest fixes.
```

### 2. The Generic Agent
**Problem:** No specific domain, overlaps with code-default
```markdown
## Role
Software engineer who writes good code

## When to use
- Any coding task
- Refactoring
- Bug fixes
```

**Fix:** Be specific or use existing agent
```markdown
## Role
NestJS multi-tenant specialist for Example Client codebase

## When to use
- Tasks mentioning "example-api", "multi-tenant", "tenant isolation"
- Patient data mutations requiring audit logs
- Project: example-client
```

### 3. The Example Overload
**Problem:** 5+ code examples in preamble
```markdown
## System preamble
Example 1: [code block]
Example 2: [code block]
Example 3: [code block]
Example 4: [code block]
Example 5: [code block]
```

**Fix:** Link to examples repo
```markdown
## System preamble
Follow patterns in examples/example-client-multi-tenant/. Key invariant: always filter by tenantId.
```

### 4. The Instruction Dump
**Problem:** Lists every possible edge case
```markdown
## System preamble
If X, do Y. Unless Z, then do A. But if B, do C. However if D...
[100 lines of if/then logic]
```

**Fix:** High-level principles + context reference
```markdown
## System preamble
Principles:
- Tenant isolation (never cross-tenant queries)
- Audit all mutations
- Fail safe (error > partial success)

See architecture.md for detailed patterns.
```

### 5. The Approval Delegator
**Problem:** Agent asks for approval instead of executing
```markdown
## System preamble
Generate options and ask user which to implement.
Present trade-offs and wait for decision.
```

**Fix:** Make decisions, document reasoning
```markdown
## System preamble
Choose the approach that best balances [criteria].
Document decision rationale in PR description.
```

## Testing New Agents

### Unit Test Template

```python
# tests/test_agents.py

def test_new_agent_routing():
    """Test that keywords route to new agent"""
    text = "Sample task with trigger keywords"
    project = "project-name"
    
    agent = infer_agent_from_context(text, text, project)
    assert agent == "new-agent-name"

def test_new_agent_access():
    """Test team access control"""
    profile = load_agent_profile("new-agent-name")
    
    # Team member has access
    assert user_can_access_agent(profile, user_teams=["team-name"])
    
    # Non-member denied
    assert not user_can_access_agent(profile, user_teams=["other-team"])

def test_new_agent_profile_valid():
    """Test agent profile loads without errors"""
    profile = load_agent_profile("new-agent-name")
    
    assert profile.name == "new-agent-name"
    assert profile.role
    assert profile.preamble
    assert profile.engine in ["claude", "antigravity", "codex"]
    assert profile.runtime in ["local", "cloud"]
```

### Integration Test

```bash
#!/bin/bash
# tests/integration/test_new_agent.sh

set -e

# Setup
export DELEGATA_USER_TEAMS="team-name"

# Create test task
TASK_ID=$(echo "Test task with keywords" | uv run delegata capture | grep -o '[0-9-]*-test-task')

# Triage (should route to new agent)
uv run delegata triage

# Verify routing
AGENT=$(uv run delegata status | grep "$TASK_ID" | awk '{print $4}')
if [ "$AGENT" != "new-agent-name" ]; then
    echo "FAIL: Expected new-agent-name, got $AGENT"
    exit 1
fi

# Dry run (check prompt builds)
uv run delegata run --dry-run --task "$TASK_ID"

# Clean up
rm "work/$TASK_ID.md"

echo "PASS: New agent routing works"
```

## Token Measurement

Track agent token usage:

```python
# scripts/measure_agent_tokens.py

import tiktoken
from pathlib import Path

enc = tiktoken.encoding_for_model("gpt-4")

def measure_agent(agent_path: Path) -> dict:
    content = agent_path.read_text()
    tokens = len(enc.encode(content))
    
    return {
        "agent": agent_path.stem,
        "tokens": tokens,
        "status": "✅ OK" if tokens < 2000 else "⚠️ TOO LARGE"
    }

# Run for all agents
agents_dir = Path("agents")
results = [measure_agent(p) for p in agents_dir.glob("*.md")]

# Print report
print(f"{'Agent':<30} {'Tokens':>8} {'Status'}")
print("-" * 50)
for r in sorted(results, key=lambda x: x["tokens"], reverse=True):
    print(f"{r['agent']:<30} {r['tokens']:>8} {r['status']}")

print(f"\nTotal agents: {len(results)}")
print(f"Average tokens: {sum(r['tokens'] for r in results) / len(results):.0f}")
print(f"Over budget: {sum(1 for r in results if r['tokens'] > 2000)}")
```

Run regularly:
```bash
uv run python scripts/measure_agent_tokens.py
```

## Agent Review Checklist (for PR reviews)

When reviewing a new agent submission:

### Content Review
- [ ] Role is clear and specific (not generic)
- [ ] "When to use" has concrete triggers
- [ ] No duplicate content from CLAUDE.md or projects/
- [ ] References context files appropriately
- [ ] No encyclopedic background dumps
- [ ] Examples are minimal and necessary

### Technical Review
- [ ] Runtime config is correct (cwd, model, engine)
- [ ] Team metadata matches org structure
- [ ] No hardcoded paths (use ${task.repo} or ${DELEGATA_ROOT})
- [ ] Context file references exist
- [ ] Agent name follows kebab-case convention

### Token Efficiency Review
- [ ] Total file <2000 tokens
- [ ] Preamble <800 words
- [ ] No redundant instructions
- [ ] Examples are <10 lines each
- [ ] Run: `uv run python scripts/measure_agent_tokens.py`

### Testing Review
- [ ] Unit test added to tests/test_agents.py
- [ ] Integration test passes
- [ ] Routing works with sample task
- [ ] Dry run completes successfully
- [ ] Live test produces expected output

### Documentation Review
- [ ] Output contract is clear
- [ ] Context files are up-to-date
- [ ] Agent purpose doesn't overlap with existing agents
- [ ] Team access is appropriate (not too restrictive)

## Maintenance Guidelines

### When to Update an Agent

**Do update when:**
- Context files change significantly
- New constraints/requirements emerge
- Routing keywords need refinement
- Output format changes
- Team membership changes

**Don't update when:**
- Underlying code changes (agent should be code-agnostic)
- Temporary fixes/workarounds (handle in task body)
- User preferences (user can override in task)

### Agent Deprecation

When retiring an agent:

1. **Mark deprecated** (add to frontmatter)
```yaml
---
deprecated: true
replacement: new-agent-name
deprecated_date: 2026-06-05
---
```

2. **Update routing** (redirect to replacement)
```python
# agents.py
DEPRECATED_AGENTS = {
    "old-agent": "new-agent",
}
```

3. **Keep file** (for historical reference, 90 days)
4. **Archive** (move to agents/deprecated/ after 90 days)
5. **Update docs** (remove from agent list, add migration note)

## Performance Optimization

### Lazy Loading

Load agent profiles on demand, not all at startup:

```python
# Current: Load all agents upfront
def list_agents():
    return [load_agent_profile(p.stem) for p in PATHS.agents.glob("*.md")]

# Optimized: Load metadata only, defer full load
def list_agents():
    return [load_agent_metadata(p.stem) for p in PATHS.agents.glob("*.md")]

def load_agent_metadata(name: str) -> dict:
    """Fast: parse frontmatter only, skip content"""
    raw = (PATHS.agents / f"{name}.md").read_text()
    fm = parse_agent_frontmatter(raw)
    return {"name": name, "teams": fm.get("teams", []), "visibility": fm.get("visibility", "public")}
```

### Caching

Cache loaded agents in memory:

```python
_AGENT_CACHE = {}

def load_agent_profile(name: str) -> AgentProfile:
    if name in _AGENT_CACHE:
        return _AGENT_CACHE[name]
    
    profile = _load_agent_profile_from_disk(name)
    _AGENT_CACHE[name] = profile
    return profile
```

## FAQ

**Q: When should I create a new agent vs. extending an existing one?**
A: Create new if: (1) distinct domain expertise, (2) different team access, (3) conflicting constraints. Extend if: minor specialization, same team, overlapping keywords.

**Q: How do I handle project-specific context without bloating the agent?**
A: Reference `projects/<name>.md` in the preamble. Add project-specific details there, not in the agent file.

**Q: Can I use the same agent for multiple projects?**
A: Yes! Use `teams: [project1, project2]` in frontmatter. Agent should be generic enough to handle both.

**Q: What if my agent needs >2000 tokens?**
A: Red flag. Options: (1) split into 2+ specialized agents, (2) move content to context files, (3) remove redundant/generic instructions, (4) compress examples.

**Q: Should I include error handling instructions?**
A: Only if domain-specific. Generic error handling (try/catch, logging) is already in CLAUDE.md.

**Q: How do I test agent changes locally?**
A: `uv run delegata run --dry-run --task <id>` shows the full prompt without executing. Review for token count and content quality.

**Q: What's the difference between tags and teams?**
A: Teams = access control (who can use). Tags = discovery/categorization (what it does). Tags don't affect access.

**Q: Can I reference external URLs in the preamble?**
A: No. Agents run offline/in restricted environments. All context must be in local files.

**Q: How do I handle multi-language agents?**
A: Use one agent per language if instructions differ significantly. If only syntax differs, use one agent with language detection: "Infer language from repo structure."

**Q: Should I version agents?**
A: No. Git history is the version control. Agent files should be living documents that evolve over time.

## Metrics & Goals

Track these metrics monthly:

| Metric | Target | Measurement |
|--------|--------|-------------|
| Avg agent token count | <1500 | `scripts/measure_agent_tokens.py` |
| Agents over 2000 tokens | 0 | Token measurement script |
| Routing accuracy | >90% | Task logs (correct agent first try) |
| Agent reuse rate | >70% | Analytics (tasks per agent) |
| Dead agents (0 uses/month) | <10% | Usage analytics |

## Examples of Well-Designed Agents

### Example 1: example-client-interop

**Why it's good:**
- Clear domain (FHIR/HL7 interoperability)
- Specific triggers (national health records, HL7, FHIR keywords)
- References external specs (FHIR R4 docs)
- Concise preamble (~500 words)
- Team-scoped (example-client + healthcare)

### Example 2: meta-planner

**Why it's good:**
- Single responsibility (decompose goals)
- Clear output contract (JSON array)
- No redundant examples
- ~400 words total
- Public (everyone can use)

### Example 3: example-org-workflow

**Why it's good:**
- Product-specific (Example Org DSL)
- References parser docs
- Minimal preamble
- Team-scoped (example-org)
- Clear success criteria

## Conclusion

Quality agents are:
- **Concise** - Say what matters, reference the rest
- **Specific** - Clear domain, clear triggers
- **Tested** - Verifiable routing and output
- **Maintainable** - Easy to update, easy to deprecate

Follow this guide to create agents that are token-efficient yet effective. Every token in an agent file is prompt overhead on every task—make them count.

---

**Last updated:** 2026-06-05  
**Owner:** Delegata Core Team  
**Review cycle:** Quarterly

</details>
