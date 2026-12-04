# Agent Team Filtering - Design Document

> `example-org` and `example-client` in this document are placeholders for agents you keep in `$DELEGATA_HOME/agents`. They are not shipped in this repository. The generic profiles live under `agents/`.

## Overview

Implement metadata-based team filtering to control agent visibility and routing based on user team membership. Allows organization-scoped agents (Example Client, Example Org) while maintaining shared generic agents.

## Design Principles

1. **Default open:** Agents without team metadata are visible to all users
2. **Explicit opt-in:** Users declare team membership via env var or config
3. **Multi-team support:** Users can belong to multiple teams (e.g., `example-client,compliance`)
4. **Backward compatible:** Existing agents work without changes
5. **Git-friendly:** Metadata in agent frontmatter, version-controlled

## Agent Metadata Schema

Add optional frontmatter to agent markdown files:

```yaml
---
teams: [example-client, compliance]        # Agent visible only to these teams
visibility: team                  # team | public | private
tags: [healthcare, country-a]     # Optional categorization
---
```

**Visibility modes:**
- `public` (default): Everyone can use this agent
- `team`: Only users in specified teams can use this agent
- `private`: Only user who created it (future: for personal agents)

**Teams field:**
- List of team identifiers (kebab-case)
- User must be in at least ONE team to see agent
- Empty = public (same as visibility: public)

## User Configuration

### Option A: Environment Variable (Simplest)
```bash
export DELEGATA_USER_TEAMS="example-client,compliance"
```

### Option B: Config File (Persistent)
```yaml
# ~/.delegata/config.yaml
user:
  name: "John Tan"
  email: "user@example.com"
  teams: [example-client, compliance]
```

### Option C: CLI Command (Interactive)
```bash
uv run delegata config teams add example-client
uv run delegata config teams add compliance
uv run delegata config teams list
uv run delegata config teams remove example-org
```

**Recommendation:** Implement Option A first (env var), add Option C later (CLI management).

## Agent Examples

### Team-Scoped Agent (Example Client)
```yaml
---
# agents/example-client-compliance.md frontmatter
teams: [example-client, compliance]
visibility: team
tags: [healthcare, country-a, data-protection]
---

# example-client-compliance

## Role
Example Client Healthcare Compliance Officer...
```

### Multi-Team Agent (Shared Between Projects)
```yaml
---
# agents/security-auditor.md frontmatter
teams: [example-client, example-org, security]
visibility: team
tags: [security, audit]
---

# security-auditor

## Role
Security auditor for codebase vulnerabilities...
```

### Public Agent (No Restrictions)
```yaml
---
# agents/code-default.md frontmatter
# No teams field = public
visibility: public
tags: [generic, code]
---

# code-default

## Role
Generic software engineer...
```

## Implementation Changes

### 1. Update `types.py` (AgentProfile)

```python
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
    cwd: Optional[str] = None
    repos: Optional[List[str]] = None
    # NEW FIELDS
    teams: List[str] = field(default_factory=list)  # Team membership required
    visibility: Literal["public", "team", "private"] = "public"
    tags: List[str] = field(default_factory=list)   # Categorization
```

### 2. Update `agents.py` (Parsing & Filtering)

```python
def parse_agent_frontmatter(raw: str) -> dict:
    """Extract frontmatter from agent markdown"""
    fm_match = re.match(r"^---\s*\n(.*?)\n---\s*\n", raw, re.DOTALL)
    if not fm_match:
        return {}
    
    import yaml
    try:
        return yaml.safe_load(fm_match.group(1)) or {}
    except yaml.YAMLError:
        return {}

def load_agent_profile(name: str) -> AgentProfile:
    path = PATHS.agents / f"{name}.md"
    raw = path.read_text(encoding="utf-8")
    
    # Parse frontmatter
    fm = parse_agent_frontmatter(raw)
    teams = fm.get("teams", [])
    if isinstance(teams, str):
        teams = [teams]
    
    # Parse existing sections
    preamble = extract_section(raw, "System preamble")
    runtime_section = extract_section(raw, "Runtime")
    runtime_parsed = parse_runtime_block(runtime_section)
    
    return AgentProfile(
        name=name,
        role=extract_section(raw, "Role"),
        when_to_use=extract_section(raw, "When to use"),
        preamble=preamble,
        runtime=runtime_parsed["runtime"],
        cwd=runtime_parsed["cwd"],
        repos=runtime_parsed["repos"],
        model=runtime_parsed["model"],
        engine=runtime_parsed["engine"],
        output_contract=extract_section(raw, "Output contract"),
        raw=raw,
        # NEW FIELDS
        teams=teams,
        visibility=fm.get("visibility", "public"),
        tags=fm.get("tags", [])
    )

def get_user_teams() -> List[str]:
    """Get current user's team membership"""
    import os
    teams_str = os.environ.get("DELEGATA_USER_TEAMS", "")
    if not teams_str:
        return []
    return [t.strip().lower() for t in teams_str.split(",") if t.strip()]

def user_can_access_agent(profile: AgentProfile, user_teams: Optional[List[str]] = None) -> bool:
    """Check if user has access to agent"""
    if user_teams is None:
        user_teams = get_user_teams()
    
    # Public agents: everyone
    if profile.visibility == "public" or not profile.teams:
        return True
    
    # Team agents: must be in at least one team
    if profile.visibility == "team":
        if not user_teams:
            return False  # No team membership = no access to team agents
        return any(team in profile.teams for team in user_teams)
    
    # Private agents: future (owner check)
    if profile.visibility == "private":
        return False
    
    return True

def list_available_agents(user_teams: Optional[List[str]] = None) -> List[str]:
    """List all agents accessible to user"""
    if user_teams is None:
        user_teams = get_user_teams()
    
    available = []
    for agent_file in PATHS.agents.glob("*.md"):
        name = agent_file.stem
        try:
            profile = load_agent_profile(name)
            if user_can_access_agent(profile, user_teams):
                available.append(name)
        except Exception:
            continue  # Skip malformed agents
    
    return sorted(available)
```

### 3. Update `cli.py` (List & Status Commands)

```python
@click.command()
def agents():
    """List all available agents for current user"""
    from .agents import list_available_agents, get_user_teams
    
    user_teams = get_user_teams()
    agents = list_available_agents(user_teams)
    
    if not agents:
        click.echo("No agents available.")
        if not user_teams:
            click.echo("\nTip: Set DELEGATA_USER_TEAMS env var to access team-specific agents.")
        return
    
    click.echo(f"Available agents ({len(agents)}):")
    if user_teams:
        click.echo(f"Your teams: {', '.join(user_teams)}\n")
    
    for name in agents:
        try:
            profile = load_agent_profile(name)
            team_badge = f" [{profile.visibility}]" if profile.visibility != "public" else ""
            tags = f" #{', #'.join(profile.tags)}" if profile.tags else ""
            click.echo(f"  • {name}{team_badge}{tags}")
        except Exception:
            click.echo(f"  • {name} (error loading)")

@click.group()
def config():
    """Manage delegata configuration"""
    pass

@config.command()
@click.argument("team")
def add_team(team: str):
    """Add team to user's membership"""
    # Future: implement config file management
    teams = get_user_teams()
    if team in teams:
        click.echo(f"Already in team: {team}")
        return
    teams.append(team)
    click.echo(f"Added to team: {team}")
    click.echo(f"\nSet environment variable:")
    click.echo(f'  export DELEGATA_USER_TEAMS="{",".join(teams)}"')

@config.command()
def list_teams():
    """List user's team memberships"""
    teams = get_user_teams()
    if not teams:
        click.echo("No team memberships.")
        click.echo("\nSet DELEGATA_USER_TEAMS env var:")
        click.echo('  export DELEGATA_USER_TEAMS="example-client,compliance"')
        return
    
    click.echo(f"Your teams ({len(teams)}):")
    for team in teams:
        click.echo(f"  • {team}")
```

### 4. Update `run.py` (Agent Access Check)

```python
def execute_task(task_id: str, dry_run: bool = False):
    """Execute task with agent access validation"""
    task = load_task(task_id)
    profile = load_agent_profile(task.frontmatter.agent)
    
    # NEW: Check agent access
    if not user_can_access_agent(profile):
        user_teams = get_user_teams()
        raise PermissionError(
            f"Agent '{profile.name}' requires team membership: {', '.join(profile.teams)}\n"
            f"Your teams: {', '.join(user_teams) if user_teams else '(none)'}\n"
            f"Set DELEGATA_USER_TEAMS env var to access this agent."
        )
    
    # Continue with execution...
```

## Agent Team Mapping

Based on current 18 agents:

| Agent | Teams | Visibility | Rationale |
|-------|-------|-----------|-----------|
| **example-client-compliance** | `[example-client, compliance]` | team | Example Client-specific, compliance domain |
| **example-client-interop** | `[example-client, healthcare]` | team | Example Client-specific, healthcare interop |
| **example-client-code** | `[example-client]` | team | Example Client codebase (example-api, multi-tenant) |
| **example-client-safety** | `[example-client, healthcare]` | team | Example Client-specific, patient safety |
| **example-client-fundraising** | `[example-client, finance]` | team | Example Client fundraising (sensitive) |
| **example-org-privacy** | `[example-org, compliance]` | team | Example Org-specific, DPO domain |
| **example-org-sow** | `[example-org, sales]` | team | Example Org-specific, SOW templates |
| **example-org-code** | `[example-org]` | team | Example Org codebase (Example App) |
| **example-org-fundraising** | `[example-org, finance]` | team | Example Org fundraising (sensitive) |
| **example-org-workflow** | `[example-org]` | team | Example Org-specific, core product |
| **security-auditor** | `[example-client, example-org, security]` | team | Shared across projects |
| **code-default** | `[]` | public | Generic, everyone |
| **code-default-cloud** | `[]` | public | Generic, everyone |
| **research-default** | `[]` | public | Generic, everyone |
| **ops-default** | `[]` | public | Generic, everyone |
| **meta-planner** | `[]` | public | Delegata system, everyone |
| **sow-generator** | `[]` | public | Generic SOW (non-Example Org) |
| **cursor** | `[]` | public | Generic, everyone |

## Migration Path

### Phase 1: Implement Core (Week 1)
1. Add frontmatter parsing to `agents.py`
2. Add team fields to `AgentProfile` dataclass
3. Implement `user_can_access_agent()` filtering
4. Update agent loading to respect teams
5. Test with env var: `DELEGATA_USER_TEAMS="example-client"`

### Phase 2: Update Agents (Week 2)
1. Add frontmatter to all Example Client agents (`teams: [example-client]`)
2. Add frontmatter to all Example Org agents (`teams: [example-org]`)
3. Leave generic agents as public (no frontmatter)
4. Test routing: Example Client user should NOT see Example Org agents

### Phase 3: CLI Commands (Week 3)
1. `delegata agents` - list available agents with team badges
2. `delegata config teams list` - show user's teams
3. `delegata config teams add/remove` - manage membership
4. Better error messages when agent access denied

### Phase 4: Advanced Features (Future)
1. Config file support (`~/.delegata/config.yaml`)
2. Private agents (owner-based access)
3. Agent discovery by tags
4. Team admin (centralized team roster)
5. Audit log (who accessed which agents)

## Testing Plan

### Unit Tests

```python
def test_parse_agent_frontmatter():
    raw = """---
teams: [example-client, compliance]
visibility: team
tags: [healthcare]
---
# Agent content"""
    fm = parse_agent_frontmatter(raw)
    assert fm["teams"] == ["example-client", "compliance"]
    assert fm["visibility"] == "team"
    assert fm["tags"] == ["healthcare"]

def test_user_can_access_public_agent():
    profile = AgentProfile(name="test", teams=[], visibility="public", ...)
    assert user_can_access_agent(profile, user_teams=[])
    assert user_can_access_agent(profile, user_teams=["example-client"])

def test_user_can_access_team_agent():
    profile = AgentProfile(name="test", teams=["example-client"], visibility="team", ...)
    assert user_can_access_agent(profile, user_teams=["example-client"])
    assert user_can_access_agent(profile, user_teams=["example-client", "compliance"])
    assert not user_can_access_agent(profile, user_teams=["example-org"])
    assert not user_can_access_agent(profile, user_teams=[])

def test_list_available_agents():
    agents = list_available_agents(user_teams=["example-client"])
    assert "example-client-compliance" in agents
    assert "code-default" in agents  # public
    assert "example-org-privacy" not in agents  # different team
```

### Integration Tests

```bash
# Test 1: No team membership (only public agents)
unset DELEGATA_USER_TEAMS
uv run delegata agents
# Expected: code-default, research-default, ops-default, sow-generator, cursor

# Test 2: Example Client team member
export DELEGATA_USER_TEAMS="example-client"
uv run delegata agents
# Expected: Example Client agents + public agents, NO Example Org agents

# Test 3: Example Org team member
export DELEGATA_USER_TEAMS="example-org"
uv run delegata agents
# Expected: Example Org agents + public agents, NO Example Client agents

# Test 4: Multi-team member
export DELEGATA_USER_TEAMS="example-client,example-org,compliance"
uv run delegata agents
# Expected: All agents

# Test 5: Task execution without team access
export DELEGATA_USER_TEAMS="example-org"
echo "Fix Example Client multi-tenant bug" | uv run delegata capture
uv run delegata triage  # Should route to example-client-code
uv run delegata run --task <task-id>
# Expected: PermissionError (Example Org user cannot use Example Client agents)
```

## Benefits

1. **Reduced clutter:** Example Client engineers only see Example Client agents, not Example Org jargon
2. **Improved routing:** Keyword matching more accurate within team scope
3. **Access control:** Sensitive agents (fundraising, compliance) restricted to authorized teams
4. **Onboarding:** New team member inherits team's agents automatically
5. **Multi-project:** Users working on multiple projects can access all relevant agents
6. **Backward compatible:** Existing agents work without changes (default public)

## Risks & Mitigations

| Risk | Impact | Mitigation |
|------|--------|-----------|
| User forgets to set env var | Can't access team agents | Clear error messages, docs |
| Wrong team assignment | Access to wrong agents | Team membership validation, audit log |
| Generic agent miscategorized | Breaks routing | Keep defaults public, test coverage |
| Frontmatter parsing errors | Agent fails to load | Graceful fallback, skip malformed agents |
| Team name typo | Agent inaccessible | CLI autocomplete, team validation |

## Future Enhancements

1. **Team registry:** Central team definitions with descriptions
2. **Role-based access:** Engineer vs. manager vs. compliance officer
3. **Dynamic teams:** LDAP/SSO integration for enterprise
4. **Agent marketplace:** Share agents across organizations (with permissions)
5. **Usage analytics:** Track which agents are used by which teams
6. **Delegation:** Team admin can grant/revoke access

## Documentation Updates

Update these files:
- `CLAUDE.md` - Add team filtering section
- `README.md` - Document DELEGATA_USER_TEAMS env var
- `docs/AGENTS.md` - Explain visibility modes and teams
- `docs/QUICKSTART.md` - Show example with team-scoped agents

## Example User Flows

### Flow 1: New Example Client Engineer
```bash
# Day 1: Onboarding
export DELEGATA_USER_TEAMS="example-client"

# Discover agents
uv run delegata agents
# Shows: example-client-compliance, example-client-interop, example-client-code, example-client-safety, example-client-fundraising, code-default, research-default...

# Create task
echo "Fix multi-tenant national health records bug" | uv run delegata capture
uv run delegata triage
# Routes to: example-client-code (keyword match + team scope)
```

### Flow 2: Compliance Officer (Multi-Team)
```bash
# Works across both projects
export DELEGATA_USER_TEAMS="example-client,example-org,compliance"

uv run delegata agents
# Shows: example-client-compliance, example-org-privacy, security-auditor, generic agents

# Data-protection audit task
echo "Review data-protection compliance for Example Client" | uv run delegata capture
# Routes to: example-client-compliance (project context + keyword)

echo "Review data-protection compliance for Example Org" | uv run delegata capture
# Routes to: example-org-privacy (project context + keyword)
```

### Flow 3: Contractor (No Team Access)
```bash
# Contractor not assigned to any team
unset DELEGATA_USER_TEAMS

uv run delegata agents
# Shows: Only public agents (code-default, research-default, ops-default, sow-generator)

# Try to access Example Client code
echo "Fix Example Client bug" | uv run delegata capture
uv run delegata triage  # Routes to: example-client-code (based on keywords)
uv run delegata run --task <id>
# Error: "Agent 'example-client-code' requires team membership: example-client"
```

## Conclusion

Option 2 provides a lightweight, git-friendly team filtering system that:
- Reduces agent clutter for team members
- Improves routing accuracy within team scope
- Provides access control for sensitive agents
- Maintains backward compatibility
- Requires minimal infrastructure (just env var)

**Recommendation:** Implement Phase 1-2 (core + agent updates) first, then add CLI commands if user adoption is good.
