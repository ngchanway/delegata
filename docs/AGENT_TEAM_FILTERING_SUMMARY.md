# Agent Team Filtering - Executive Summary

> `example-org` and `example-client` in this document are placeholders for agents you keep in `$DELEGATA_HOME/agents`. They are not shipped in this repository. The generic profiles live under `agents/`.

## What This Solves

**Problem:** 
- Example Client engineers see Example Org-specific agents (irrelevant noise)
- Example Org engineers see Example Client healthcare jargon (confusion)
- Contractors have no business seeing company-internal agents
- Sensitive agents (fundraising, compliance) accessible to everyone

**Solution:**
Metadata-based team filtering that restricts agent visibility based on user team membership. Simple, git-friendly, backward compatible.

## How It Works

### 1. Add Team Metadata to Agents
```yaml
---
teams: [example-client, compliance]
visibility: team
tags: [healthcare, data-protection]
---
```

### 2. User Declares Team Membership
```bash
export DELEGATA_USER_TEAMS="example-client,compliance"
```

### 3. System Filters Agents
- User sees only agents they have access to (team agents + public agents)
- Task execution validates agent access at runtime
- Clear error messages when access denied

## Key Features

✅ **Default open** - Agents without frontmatter remain public  
✅ **Multi-team support** - Users can belong to multiple teams  
✅ **Backward compatible** - Existing agents work without changes  
✅ **Git-friendly** - Metadata in agent markdown files  
✅ **Zero infrastructure** - Just an environment variable  
✅ **Clear errors** - Helpful messages when access denied  
✅ **Shared agents** - Security-auditor accessible to both Example Client + Example Org  

## Agent Distribution

| Category | Count | Examples |
|----------|-------|----------|
| **Public agents** | 7 | code-default, research-default, ops-default, sow-generator |
| **Example Client team agents** | 5 | example-client-code, example-client-compliance, example-client-interop, example-client-fundraising |
| **Example Org team agents** | 5 | example-org-code, example-org-privacy, example-org-fundraising, example-org-sow |
| **Shared agents** | 1 | security-auditor (example-client + example-org + security) |
| **Total** | 18 | - |

## Example User Scenarios

### Scenario 1: Example Client Engineer
```bash
export DELEGATA_USER_TEAMS="example-client"
uv run delegata agents
# Shows: 5 Example Client agents + 1 shared security agent + 7 public = 13 agents
# Hides: 5 Example Org agents
```

### Scenario 2: Example Org Engineer
```bash
export DELEGATA_USER_TEAMS="example-org"
uv run delegata agents
# Shows: 5 Example Org agents + 1 shared security agent + 7 public = 13 agents
# Hides: 5 Example Client agents
```

### Scenario 3: Compliance Officer (Multi-Team)
```bash
export DELEGATA_USER_TEAMS="example-client,example-org,compliance"
uv run delegata agents
# Shows: ALL 18 agents (access to both projects)
```

### Scenario 4: Contractor (No Teams)
```bash
unset DELEGATA_USER_TEAMS
uv run delegata agents
# Shows: Only 7 public agents
# Hides: All team-specific agents (both Example Client and Example Org)
```

## Implementation Complexity

**Code Changes Required:**
- `delegata/types.py` - Add 3 fields to AgentProfile dataclass (~5 lines)
- `delegata/agents.py` - Frontmatter parsing + filtering logic (~100 lines)
- `delegata/cli.py` - Update agents command, add config command (~80 lines)
- `delegata/run.py` - Agent access validation (~15 lines)
- Agent files - Add frontmatter to 11 agents (~5 lines each)

**Total:** ~250 lines of Python + frontmatter updates

**Timeline:** 2-3 days for implementation + testing + documentation

## Benefits

### For Users
1. **Reduced noise:** Only see relevant agents (13 instead of 18)
2. **Clearer routing:** Keyword matching more accurate within team scope
3. **Better onboarding:** New team member inherits team's agents automatically
4. **Multi-project:** Work on multiple projects seamlessly

### For Organization
1. **Access control:** Sensitive agents (fundraising) restricted to authorized teams
2. **Knowledge scoping:** Example Client domain knowledge stays with Example Client team
3. **Compliance:** Audit who can access which agents (future)
4. **Scalability:** Patterns for 5+ projects, 50+ agents

### For System
1. **Maintainability:** Clear agent ownership via team metadata
2. **Discoverability:** Tags enable agent search (future)
3. **Flexibility:** Multi-team agents enable cross-functional work
4. **Simplicity:** No database, no complex permissions, just env var

## Risks & Mitigations

| Risk | Impact | Mitigation |
|------|--------|-----------|
| User forgets env var | Can't access team agents | Clear CLI hints, docs |
| Wrong team assignment | Wrong agents visible | Validate team names, audit log |
| Frontmatter syntax error | Agent fails to load | Graceful fallback, warning message |
| Performance overhead | Slower agent listing | Cache metadata (~1ms impact, negligible) |

## Comparison to Alternatives

### Option 1: Git-Based (Separate Repos)
- **Pro:** Uses existing git permissions
- **Con:** Manual sync, potential conflicts, harder to share agents

### Option 2: Metadata-Based (THIS APPROACH)
- **Pro:** Centralized, fine-grained, no infra, git-friendly
- **Con:** Requires env var setup per user

### Option 3: Agent Registry (Database)
- **Pro:** Enterprise-ready, audit trail, dynamic permissions
- **Con:** Infrastructure overhead, overkill for small teams

**Verdict:** Option 2 (metadata) is the sweet spot for 2-3 projects, 5-15 people.

## Files to Review

1. **Design doc:** `docs/AGENT_TEAM_FILTERING.md` (comprehensive design, all details)
2. **POC code:** `examples/agent-team-filtering-poc.md` (working Python implementation)
3. **Migration guide:** `examples/agent-frontmatter-migration.md` (step-by-step agent updates)
4. **This summary:** `docs/AGENT_TEAM_FILTERING_SUMMARY.md` (you are here)

## Decision Points

### ✅ Recommended for Immediate Implementation

**Rationale:**
- Solves real problem (agent clutter, wrong routing)
- Low complexity (250 lines, 2-3 days)
- High value (better UX, access control, scalability)
- No infrastructure needed (just env var)
- Backward compatible (existing agents work)

**Suggested phases:**
1. **Phase 1 (Week 1):** Implement core (types, agents, filtering)
2. **Phase 2 (Week 2):** Update 11 agents with frontmatter
3. **Phase 3 (Week 3):** CLI commands (agents, config teams)
4. **Phase 4 (Future):** Advanced features (config file, private agents, audit log)

### ⏸️ Consider Deferring If...

- Only 1 project (no multi-tenant agent scenario)
- <5 agents total (noise not an issue)
- No sensitive agents (fundraising, compliance all public)
- Team membership changes frequently (env var becomes burden)

In these cases, current flat agent structure may suffice.

## Metrics to Track (Post-Launch)

1. **Adoption:** % of users with DELEGATA_USER_TEAMS set
2. **Agent usage:** Which agents used by which teams (analytics)
3. **Access denials:** How often users hit PermissionError (indicates wrong routing)
4. **Task routing accuracy:** % tasks routed to correct agent first try
5. **User feedback:** Qualitative feedback from team members

## Next Steps

1. **Decision:** Approve/defer this feature
2. **If approved:**
   - Assign developer (2-3 days work)
   - Review design doc + POC code
   - Implement Phase 1 (core functionality)
   - Test with sample agents
   - Roll out Phase 2 (agent frontmatter updates)
   - Document + communicate to team
3. **If deferred:**
   - Archive docs to `docs/proposals/` for future reference
   - Monitor agent count and team growth
   - Revisit when pain points emerge

## Questions?

- **Technical:** See `docs/AGENT_TEAM_FILTERING.md` for implementation details
- **Code examples:** See `examples/agent-team-filtering-poc.md` for POC
- **Migration:** See `examples/agent-frontmatter-migration.md` for step-by-step guide
- **Discussion:** Open GitHub issue or Slack thread

---

**Status:** ✅ Proposal Ready for Review  
**Estimated effort:** 2-3 days (implementation + testing + docs)  
**Complexity:** Low-Medium  
**Value:** High  
**Recommendation:** Implement Phase 1-2, defer Phase 3-4 until adoption proven
