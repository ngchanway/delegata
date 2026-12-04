# Agent Development Quick Start

> `example-org` and `example-client` in this document are placeholders for agents you keep in `$DELEGATA_HOME/agents`. They are not shipped in this repository. The generic profiles live under `agents/`.

## Token Budgets

| Section | Target | Limit |
|---------|--------|-------|
| Role | 50-150 words | 1-2 sentences |
| When to use | 50-100 words | 3-5 bullet points |
| System preamble | 200-800 words | Core instructions only |
| Output contract | 50-150 words | Format specification |
| **Total agent file** | **<1500 words** | **<2000 tokens** |

## Core Principles

1. **Reference, don't repeat** - Link to CLAUDE.md, projects/, policies/ instead of duplicating
2. **Specific > generic** - Clear domain, clear triggers, clear constraints
3. **One agent, one purpose** - Split if trying to cover too much
4. **Examples are expensive** - Use 1-2 max, <10 lines each
5. **Test before commit** - Routing, dry run, live run

## 7-Step Workflow

### 1. Define Scope
```bash
# Answer first:
# - What specific problem does this solve?
# - Can I extend an existing agent instead?
# - What keywords should route to this agent?
# - Who needs access (team vs public)?
```

### 2. Create File from Template
```bash
cp docs/AGENT_TEMPLATE.md agents/new-agent-name.md
# Edit: role, when-to-use, preamble, runtime
```

### 3. Add Context Files (only if needed)
```bash
# Create ONLY if:
# - Not covered in existing project files
# - Reusable across tasks (not one-off)
# - Stable over time (not changing weekly)
```

### 4. Test Routing
```bash
echo "Sample task with keywords" | uv run delegata capture
uv run delegata triage
uv run delegata status | grep "agent: new-agent-name"
```

### 5. Dry Run
```bash
uv run delegata run --dry-run --task <task-id>
# Check: prompt builds, context loads, no token overflow
```

### 6. Live Test
```bash
uv run delegata run --task <task-id>
# Verify: matches output contract, completes successfully
```

### 7. Commit
```bash
git add agents/new-agent-name.md
git commit -m "feat: add [agent-name] agent for [purpose]"
```

## Quality Checklist

Before submitting, verify all:

**Clarity**
- [ ] Role is 1-2 sentences, domain-specific
- [ ] "When to use" has 3-5 concrete triggers
- [ ] Instructions are actionable (no vague advice)

**Token Efficiency**
- [ ] Total file <2000 tokens (~1500 words)
- [ ] No content duplicated from CLAUDE.md/projects/
- [ ] References context files instead of repeating
- [ ] Examples: 0-2 max, <10 lines each

**Correctness**
- [ ] Runtime config valid (cwd, model, engine)
- [ ] Context file references exist
- [ ] Team metadata matches org structure

**Testability**
- [ ] Clear success criteria in output contract
- [ ] Sample task routes correctly
- [ ] Dry run passes
- [ ] Live test produces expected output

**Team Scoping**
- [ ] Team metadata appropriate (not too restrictive)
- [ ] Visibility set correctly (team vs public)
- [ ] Tags relevant and consistent

## Token Efficiency Techniques

### ❌ Bad: Duplicate context (400 tokens wasted)
```markdown
You are a healthcare compliance expert working on Example Client.
Example Client is a multi-tenant SaaS platform in Country A/B.
[500 words of background already in projects/example-client.md]
```

### ✅ Good: Reference context (50 tokens)
```markdown
Healthcare compliance for Example Client (context: projects/example-client.md).
Flag health-ministry and data-protection violations, suggest compliant alternatives.
```

### ❌ Bad: Generic instructions (300 tokens wasted)
```markdown
Write clean code. Test thoroughly. Document changes.
Handle edge cases. Follow best practices. Write descriptive commits.
[Another 300 words of generic advice]
```

### ✅ Good: Specific behaviors (100 tokens)
```markdown
Required behaviors:
- Maintain tenant isolation (never cross-tenant queries)
- Add audit logs for patient data mutations
- Use existing Prisma models (no schema changes)

See agents/code-default.md for general standards.
```

### ❌ Bad: Multiple examples (200 tokens wasted)
```markdown
Example 1: [10 lines]
Example 2: [10 lines]
Example 3: [10 lines]
Example 4: [10 lines]
```

### ✅ Good: Reference pattern file (30 tokens)
```markdown
Audit log pattern: `await auditLog.create({userId, action, metadata})`
Apply to all mutations (examples/audit-patterns.ts).
```

## Token Measurement

Check your agent size:
```bash
uv run python scripts/measure_agent_tokens.py
```

Flags agents >2000 tokens, shows average and outliers.

## Common Mistakes

See `docs/AGENT_ANTIPATTERNS.md` for detailed anti-patterns:
- Encyclopedia agent (too much domain knowledge)
- Generic agent (overlaps with code-default)
- Example overload (5+ code examples)
- Instruction dump (100 lines of if/then logic)
- Approval delegator (asks instead of executing)

## Testing

See `docs/AGENT_TESTING.md` for test templates and integration tests.

## Maintenance

See `docs/AGENT_MAINTENANCE.md` for update guidelines and deprecation workflow.

## Template

See `docs/AGENT_TEMPLATE.md` for copy-paste ready agent structure.

---

**Quick reference:** This guide + template = ~800 tokens (vs 8500 in full guidelines).  
**Load on-demand:** Anti-patterns, testing, maintenance docs only when needed.
