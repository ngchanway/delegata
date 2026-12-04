# Agent Frontmatter Migration Guide

> `example-org` and `example-client` in this document are placeholders for agents you keep in `$DELEGATA_HOME/agents`. They are not shipped in this repository. The generic profiles live under `agents/`.

## Before & After Examples

### Example 1: Example Client Compliance Agent

**Before (current):**
```markdown
# example-client-compliance

## Role

Example Client Healthcare Compliance Officer: handles multi-jurisdiction regulatory compliance...
```

**After (with frontmatter):**
```markdown
---
teams: [example-client, compliance]
visibility: team
tags: [healthcare, country-a, country-b, data-protection, health-ministry]
---

# example-client-compliance

## Role

Example Client Healthcare Compliance Officer: handles multi-jurisdiction regulatory compliance...
```

### Example 2: Example Org DPO Agent

**Before:**
```markdown
# example-org-privacy

## Role

Example Org Data Protection Officer: handles a national data-protection law, SOC2...
```

**After:**
```markdown
---
teams: [example-org, compliance]
visibility: team
tags: [data-protection, soc2, security-questionnaire, workflow-automation]
---

# example-org-privacy

## Role

Example Org Data Protection Officer: handles a national data-protection law, SOC2...
```

### Example 3: Generic Code Agent (Public)

**Before:**
```markdown
# code-default

## Role

Generic software engineer for any codebase.
```

**After (Option A - No frontmatter):**
```markdown
# code-default

## Role

Generic software engineer for any codebase.
```

**After (Option B - Explicit public):**
```markdown
---
visibility: public
tags: [generic, code]
---

# code-default

## Role

Generic software engineer for any codebase.
```

**Recommendation:** Use Option A (no frontmatter) for truly generic agents to keep files clean.

### Example 4: Shared Security Agent

**Before:**
```markdown
# security-auditor

## Role

Security auditor for codebase vulnerabilities.
```

**After:**
```markdown
---
teams: [example-client, example-org, security]
visibility: team
tags: [security, audit, penetration-testing, owasp]
---

# security-auditor

## Role

Security auditor for codebase vulnerabilities.
```

## Complete Agent Mapping Table

| Agent File | Teams | Visibility | Tags | Rationale |
|------------|-------|-----------|------|-----------|
| **example-client-safety.md** | `[example-client, healthcare]` | team | `[healthcare, patient-safety, iso-14971, medication]` | Example Client-specific, clinical domain |
| **example-client-code.md** | `[example-client]` | team | `[nestjs, multi-tenant, prisma, healthcare]` | Example Client codebase only |
| **example-client-compliance.md** | `[example-client, compliance]` | team | `[healthcare, country-a, country-b, data-protection, health-ministry]` | Example Client compliance + shared with compliance team |
| **example-client-interop.md** | `[example-client, healthcare]` | team | `[fhir, hl7, interoperability, national-health-records, health-data]` | Example Client healthcare interop |
| **example-client-fundraising.md** | `[example-client, finance]` | team | `[fundraising, series-b, metrics, saas, investors]` | Sensitive, Example Client fundraising |
| **example-org-code.md** | `[example-org]` | team | `[python, fastapi, example-app, workflow-automation]` | Example Org codebase only |
| **example-org-privacy.md** | `[example-org, compliance]` | team | `[data-protection, soc2, security-questionnaire, privacy]` | Example Org compliance + shared with compliance team |
| **example-org-fundraising.md** | `[example-org, finance]` | team | `[fundraising, series-a, metrics, investors]` | Sensitive, Example Org fundraising |
| **example-org-sow.md** | `[example-org, sales]` | team | `[sow, proposals, enterprise, professional-services]` | Example Org sales domain |
| **example-org-workflow.md** | `[example-org]` | team | `[core-product, text-to-workflow, parser, dsl]` | Example Org core product |
| **security-auditor.md** | `[example-client, example-org, security]` | team | `[security, audit, owasp, penetration-testing]` | Shared security work |
| **code-default.md** | `[]` | public | `[generic, code]` | Generic, everyone |
| **code-default-cloud.md** | `[]` | public | `[generic, code, cloud]` | Generic, everyone |
| **research-default.md** | `[]` | public | `[generic, research, knowledge]` | Generic, everyone |
| **ops-default.md** | `[]` | public | `[generic, ops, devops]` | Generic, everyone |
| **meta-planner.md** | `[]` | public | `[delegata, planning, meta]` | Delegata system, everyone |
| **sow-generator.md** | `[]` | public | `[generic, sow, proposals]` | Generic SOW (not Example Org-specific) |
| **cursor.md** | `[]` | public | `[generic, cursor, code]` | Generic, everyone |

## Migration Script

```bash
#!/bin/bash
# migrate-agents.sh - Add frontmatter to team-scoped agents

set -e

AGENTS_DIR="agents"

# Function to add frontmatter to agent file
add_frontmatter() {
    local file="$1"
    local teams="$2"
    local visibility="$3"
    local tags="$4"
    
    echo "Updating $file..."
    
    # Create frontmatter
    local frontmatter="---
teams: [$teams]
visibility: $visibility
tags: [$tags]
---

"
    
    # Read current content
    local content=$(cat "$AGENTS_DIR/$file")
    
    # Write new content with frontmatter
    echo "$frontmatter$content" > "$AGENTS_DIR/$file"
}

# Example Client agents
add_frontmatter "example-client-safety.md" "example-client, healthcare" "team" "healthcare, patient-safety, iso-14971, medication"
add_frontmatter "example-client-code.md" "example-client" "team" "nestjs, multi-tenant, prisma, healthcare"
add_frontmatter "example-client-compliance.md" "example-client, compliance" "team" "healthcare, country-a, country-b, data-protection, health-ministry"
add_frontmatter "example-client-interop.md" "example-client, healthcare" "team" "fhir, hl7, interoperability, national-health-records, health-data"
add_frontmatter "example-client-fundraising.md" "example-client, finance" "team" "fundraising, series-b, metrics, saas, investors"

# Example Org agents
add_frontmatter "example-org-code.md" "example-org" "team" "python, fastapi, example-app, workflow-automation"
add_frontmatter "example-org-privacy.md" "example-org, compliance" "team" "data-protection, soc2, security-questionnaire, privacy"
add_frontmatter "example-org-fundraising.md" "example-org, finance" "team" "fundraising, series-a, metrics, investors"
add_frontmatter "example-org-sow.md" "example-org, sales" "team" "sow, proposals, enterprise, professional-services"
add_frontmatter "example-org-workflow.md" "example-org" "team" "core-product, text-to-workflow, parser, dsl"

# Shared agents
add_frontmatter "security-auditor.md" "example-client, example-org, security" "team" "security, audit, owasp, penetration-testing"

# Public agents - NO CHANGES (leave without frontmatter)
# - code-default.md
# - code-default-cloud.md
# - research-default.md
# - ops-default.md
# - meta-planner.md
# - sow-generator.md
# - cursor.md

echo "Migration complete!"
echo ""
echo "Next steps:"
echo "1. Review changes: git diff agents/"
echo "2. Test with different DELEGATA_USER_TEAMS values"
echo "3. Commit: git commit -am 'feat: add team filtering to agents'"
```

## Manual Migration Checklist

For each team-scoped agent:

- [ ] Identify which team(s) should access this agent
- [ ] Choose appropriate tags (2-5 relevant keywords)
- [ ] Add frontmatter block at top of file
- [ ] Ensure YAML is valid (proper indentation, brackets, commas)
- [ ] Test agent loading: `uv run python -c "from delegata.agents import load_agent_profile; print(load_agent_profile('agent-name'))"`

For public agents:
- [ ] Leave as-is (no frontmatter needed)
- [ ] Or optionally add `visibility: public` for clarity

## Testing After Migration

### Test 1: No Team Membership
```bash
unset DELEGATA_USER_TEAMS
uv run delegata agents

# Expected: Only public agents (7)
# - code-default
# - code-default-cloud
# - cursor
# - meta-planner
# - ops-default
# - research-default
# - sow-generator

# Should NOT show:
# - example-client-* agents
# - example-org-* agents
# - example-client-fundraising
# - security-auditor
```

### Test 2: Example Client Team Member
```bash
export DELEGATA_USER_TEAMS="example-client"
uv run delegata agents

# Expected: Example Client agents + public agents (12)
# Team Agents (5):
#   - example-client-safety
#   - example-client-code
#   - example-client-compliance
#   - example-client-interop
#   - example-client-fundraising
#   - security-auditor (shared)
# Public Agents (7):
#   - code-default, code-default-cloud, cursor, meta-planner, ops-default, research-default, sow-generator

# Should NOT show:
# - example-org-* agents
```

### Test 3: Example Org Team Member
```bash
export DELEGATA_USER_TEAMS="example-org"
uv run delegata agents

# Expected: Example Org agents + public agents (12)
# Team Agents (6):
#   - example-org-code
#   - example-org-privacy
#   - example-org-fundraising
#   - example-org-sow
#   - example-org-workflow
#   - security-auditor (shared)
# Public Agents (7):
#   - code-default, code-default-cloud, cursor, meta-planner, ops-default, research-default, sow-generator

# Should NOT show:
# - example-client-* agents
# - example-client-fundraising
```

### Test 4: Multi-Team Member
```bash
export DELEGATA_USER_TEAMS="example-client,example-org,compliance"
uv run delegata agents

# Expected: ALL agents (18)
# Should show both Example Client and Example Org agents
```

### Test 5: Access Denied
```bash
export DELEGATA_USER_TEAMS="example-org"

# Create Example Client task
echo "Fix national health records bug in example-api" | uv run delegata capture
uv run delegata triage
# Routes to: example-client-code

# Try to run (should fail)
uv run delegata run --task <task-id>

# Expected error:
# PermissionError: Access denied: Agent 'example-client-code' requires team membership.
# Agent teams: example-client
# Your teams: example-org
#
# To access this agent, add yourself to one of its teams:
#   export DELEGATA_USER_TEAMS="example-org,example-client"
```

### Test 6: Agent Routing with Team Filter
```bash
export DELEGATA_USER_TEAMS="example-client"

# Compliance task (should route to example-client-compliance)
echo "Review data-protection compliance for Example Client" | uv run delegata capture --project example-client
uv run delegata triage
# Expected: agent=example-client-compliance

# Code task (should route to example-client-code)
echo "Fix multi-tenant bug in NestJS" | uv run delegata capture --project example-client
uv run delegata triage
# Expected: agent=example-client-code

# Generic task (should route to code-default - public agent)
echo "Refactor utility function" | uv run delegata capture
uv run delegata triage
# Expected: agent=code-default (public agent, always accessible)
```

## Git Workflow

```bash
# Create feature branch
git checkout -b feat/agent-team-filtering

# Add frontmatter to agents (manual or via script)
# Review changes
git diff agents/

# Stage changes
git add agents/example-client-*.md
git add agents/example-org-*.md
git add agents/example-client-fundraising.md
git add agents/security-auditor.md

# Commit
git commit -m "feat: add team filtering metadata to specialized agents

- Add frontmatter with teams, visibility, tags to 11 agents
- Example Client agents: example-client-safety, example-client-code, example-client-compliance, example-client-interop, example-client-fundraising
- Example Org agents: example-org-code, example-org-privacy, example-org-fundraising, example-org-sow, example-org-workflow
- Shared agents: security-auditor (example-client + example-org + security teams)
- Public agents remain unchanged (no frontmatter)

Supports team-based agent filtering via DELEGATA_USER_TEAMS env var."

# Push and test
git push origin feat/agent-team-filtering

# Merge to main after testing
git checkout main
git merge feat/agent-team-filtering
git push origin main
```

## Rollback Plan

If team filtering causes issues:

### Option 1: Remove Frontmatter
```bash
# Remove frontmatter from all agents
for f in agents/*.md; do
    # Skip if no frontmatter
    if ! head -n 1 "$f" | grep -q "^---$"; then
        continue
    fi
    
    # Extract content after frontmatter
    sed -i.bak '/^---$/,/^---$/d' "$f"
    
    echo "Removed frontmatter from $f"
done

git commit -am "revert: remove agent team filtering frontmatter"
git push
```

### Option 2: Set All Users to All Teams
```bash
# Temporary workaround: grant everyone access to all teams
export DELEGATA_USER_TEAMS="example-client,example-org,compliance,security,finance,sales"

# Add to ~/.bashrc or ~/.zshrc for persistence
echo 'export DELEGATA_USER_TEAMS="example-client,example-org,compliance,security,finance,sales"' >> ~/.bashrc
```

### Option 3: Revert Git Commit
```bash
git revert <commit-sha>
git push
```

## Performance Considerations

**Agent Loading:**
- Frontmatter parsing adds ~1ms per agent (negligible)
- `list_available_agents()` loads all agents to filter: ~20ms for 18 agents
- Cache loaded agents in memory if performance becomes issue

**Routing:**
- Agent access check adds ~0.5ms (one dict lookup)
- No impact on task execution performance

**Optimization (if needed):**
```python
# Cache agent metadata in memory
_AGENT_METADATA_CACHE = {}

def load_agent_metadata(name: str) -> dict:
    """Load only frontmatter (fast)"""
    if name in _AGENT_METADATA_CACHE:
        return _AGENT_METADATA_CACHE[name]
    
    path = PATHS.agents / f"{name}.md"
    raw = path.read_text(encoding="utf-8")
    fm = parse_agent_frontmatter(raw)
    
    _AGENT_METADATA_CACHE[name] = {
        'teams': fm.get('teams', []),
        'visibility': fm.get('visibility', 'public'),
        'tags': fm.get('tags', [])
    }
    return _AGENT_METADATA_CACHE[name]
```

## FAQ

**Q: What if I forget to set DELEGATA_USER_TEAMS?**
A: You'll only see public agents. CLI will show a helpful tip about setting the env var.

**Q: Can I belong to multiple teams?**
A: Yes! `export DELEGATA_USER_TEAMS="example-client,example-org,compliance"`

**Q: What happens if agent has typo in frontmatter?**
A: Agent loading fails gracefully, logs warning, agent is skipped. Fix YAML syntax and reload.

**Q: Can I add teams to an agent dynamically?**
A: Yes, edit the agent file and add team to `teams` list. Changes take effect immediately.

**Q: How do I make a private agent?**
A: Set `visibility: private` in frontmatter. (Future: will check ownership)

**Q: Do tags affect routing?**
A: No, tags are for discovery/categorization only. Routing uses keywords in task body.

**Q: Can I share security-auditor across both projects?**
A: Yes! Use multi-team: `teams: [example-client, example-org, security]`. Any member of those teams can use it.

**Q: What if I create a task with unavailable agent?**
A: Task is created (triage works), but execution fails with PermissionError. Helpful message shows required teams.

## Next Steps

1. **Implement core functionality** (types.py, agents.py)
2. **Run migration script** (add frontmatter to 11 agents)
3. **Test thoroughly** (unit tests + integration tests)
4. **Update CLI** (agents command, config teams command)
5. **Document** (README, CLAUDE.md, user guide)
6. **Deploy** (merge to main, communicate to team)

**Timeline:** ~2-3 days for implementation + testing + docs
