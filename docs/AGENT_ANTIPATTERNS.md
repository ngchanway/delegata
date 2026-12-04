# Agent Anti-Patterns

> `example-org` and `example-client` in this document are placeholders for agents you keep in `$DELEGATA_HOME/agents`. They are not shipped in this repository. The generic profiles live under `agents/`.

Common mistakes when creating agents, with fixes.

## 1. The Encyclopedia Agent

**Problem:** Tries to pack entire domain knowledge into preamble.

### ❌ Bad (400+ tokens wasted)
```markdown
## System preamble

Healthcare regulations include:
- Health ministry guidelines for electronic health records [20 lines]
- National data-protection requirements [15 lines]
- Multi-tenant architecture patterns [10 lines]
- NestJS best practices [15 lines]
- Prisma schema design [10 lines]
- Audit logging requirements [10 lines]

[Total: 80 lines = ~800 tokens of background]
```

### ✅ Good (50 tokens)
```markdown
## System preamble

Healthcare compliance reviewer for Example Client.

Context: projects/example-client.md, policies/health-ministry-guidelines.md, policies/data-protection.md

Focus: Flag violations, suggest compliant fixes.
```

**Why it works:** Context files are loaded on-demand. Agent preamble just references them.

---

## 2. The Generic Agent

**Problem:** No specific domain, overlaps with existing general-purpose agents.

### ❌ Bad (creates duplicate agent)
```markdown
---
teams: []
visibility: public
---

# code-helper

## Role
Software engineer who writes good code and follows best practices

## When to use
- Any coding task
- Refactoring
- Bug fixes
- Feature development
```

**Why bad:** This is just `code-default` with a different name.

### ✅ Good (specific domain)
```markdown
---
teams: [example-client]
visibility: team
---

# example-client-code

## Role
NestJS multi-tenant specialist for Example Client codebase (example-api)

## When to use
- Tasks mentioning "example-api", "multi-tenant", "tenant isolation"
- Patient data mutations requiring audit logs
- Project: example-client
```

**Why it works:** Clear domain (Example Client), specific tech stack (NestJS multi-tenant), concrete triggers.

---

## 3. The Example Overload

**Problem:** 5+ code examples consuming hundreds of tokens.

### ❌ Bad (300+ tokens wasted)
```markdown
## System preamble

Example 1: Basic audit log
```typescript
await auditLog.create({
  userId: ctx.userId,
  action: 'PATIENT_CREATE',
  metadata: { patientId }
})
```

Example 2: Update with diff
```typescript
await auditLog.create({
  userId: ctx.userId,
  action: 'PATIENT_UPDATE',
  metadata: { patientId, diff }
})
```

Example 3: Delete with reason
```typescript
await auditLog.create({
  userId: ctx.userId,
  action: 'PATIENT_DELETE',
  metadata: { patientId, reason }
})
```

Example 4: Bulk operation
[10 more lines]

Example 5: Error case
[10 more lines]
```

### ✅ Good (30 tokens)
```markdown
## System preamble

Audit log pattern:
```typescript
await auditLog.create({ userId, action, metadata })
```

Apply to all patient data mutations. See examples/audit-log-patterns.ts for edge cases.
```

**Why it works:** One canonical example + reference file. Edge cases externalized.

---

## 4. The Instruction Dump

**Problem:** Hundreds of lines of if/then logic trying to cover every edge case.

### ❌ Bad (500+ tokens of branching logic)
```markdown
## System preamble

If the task involves patient data:
  - Check if user has PATIENT_READ permission
  - If creating, also check PATIENT_CREATE
  - If updating, check PATIENT_UPDATE and verify ownership
  - If deleting, check PATIENT_DELETE and require approval
  - Unless it's a soft delete, then PATIENT_UPDATE is sufficient
  - But if the patient has active appointments:
    - Block deletion
    - Suggest soft delete
    - Unless force flag is set
    - But never force delete if medical records exist
    
If the task involves appointments:
  [Another 50 lines of conditional logic]

If the task involves billing:
  [Another 50 lines]
  
[Continues for 100+ lines]
```

### ✅ Good (80 tokens)
```markdown
## System preamble

Patient data operations follow role-based access control (see policies/rbac.md).

Core principles:
- Verify permissions before mutations
- Soft delete over hard delete
- Block operations with active dependencies
- Audit all changes

Detailed rules: policies/patient-data-access.md
```

**Why it works:** High-level principles + reference to comprehensive policy file.

---

## 5. The Approval Delegator

**Problem:** Agent generates options and asks user to choose instead of executing.

### ❌ Bad (agent abdicates responsibility)
```markdown
## System preamble

When refactoring code:
1. Generate 3 possible approaches
2. List pros/cons for each
3. Present to user for decision
4. Wait for user to select approach
5. Then implement the selected approach

When fixing bugs:
1. Analyze root cause
2. Present multiple fix options
3. Ask user which to implement
4. Wait for approval
5. Then implement
```

**Why bad:** User wants execution, not a menu. This creates extra back-and-forth.

### ✅ Good (agent makes informed decisions)
```markdown
## System preamble

Choose the approach that best balances:
- Code clarity (prefer explicit over clever)
- Performance (measure, don't guess)
- Maintainability (future-proof patterns)

Document decision rationale in commit message.

If trade-offs are genuinely ambiguous (e.g., major architectural choice), present options. Otherwise, decide and execute.
```

**Why it works:** Agent uses judgment, documents reasoning, only escalates major decisions.

---

## Quick Checks

Before submitting an agent, check for these red flags:

| Red Flag | What to Do |
|----------|-----------|
| Preamble >1000 words | Move content to context files |
| 3+ code examples | Keep 1, link to examples/ repo |
| Generic "best practices" | Remove or make domain-specific |
| Overlaps with existing agent | Merge or differentiate clearly |
| Lists every edge case | High-level principles + policy file |
| "Ask user which..." | Make decisions, document why |
| Total file >2000 tokens | Split into 2 agents or compress |

## Fixing Existing Agents

If an existing agent violates these patterns:

1. **Measure first:** `uv run python scripts/measure_agent_tokens.py`
2. **Identify bloat:** Which section is oversized?
3. **Extract to context:** Move domain knowledge to `projects/` or `policies/`
4. **Compress examples:** Keep 1, link to `examples/` repo
5. **Verify routing:** Test that compression doesn't break routing
6. **Re-measure:** Confirm token reduction

Target: 30-50% reduction without quality loss.

---

**Use this guide during:** Agent creation, PR reviews, refactoring existing agents.
