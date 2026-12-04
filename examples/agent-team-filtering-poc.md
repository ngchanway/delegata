# Agent Team Filtering - Proof of Concept

> `example-org` and `example-client` in this document are placeholders for agents you keep in `$DELEGATA_HOME/agents`. They are not shipped in this repository. The generic profiles live under `agents/`.

## Sample Agent Frontmatter

### Example Client Team-Scoped Agent
```yaml
---
teams: [example-client, compliance]
visibility: team
tags: [healthcare, country-a, data-protection, health-ministry]
---

# example-client-compliance

## Role
Example Client Healthcare Compliance Officer...
```

### Example Org Team-Scoped Agent
```yaml
---
teams: [example-org, compliance]
visibility: team
tags: [workflow-automation, data-protection, soc2]
---

# example-org-privacy

## Role
Example Org Data Protection Officer...
```

### Multi-Team Shared Agent
```yaml
---
teams: [example-client, example-org, security]
visibility: team
tags: [security, audit, penetration-testing]
---

# security-auditor

## Role
Security auditor for codebase vulnerabilities...
```

### Public Agent (No Restrictions)
```yaml
---
# No frontmatter = public agent
---

# code-default

## Role
Generic software engineer...
```

## Implementation (agents.py)

```python
import os
import re
import yaml
from typing import Optional, List, Dict
from pathlib import Path

def parse_agent_frontmatter(raw: str) -> dict:
    """Extract YAML frontmatter from agent markdown"""
    fm_match = re.match(r"^---\s*\n(.*?)\n---\s*\n", raw, re.DOTALL)
    if not fm_match:
        return {}
    
    try:
        return yaml.safe_load(fm_match.group(1)) or {}
    except yaml.YAMLError as e:
        print(f"Warning: Failed to parse agent frontmatter: {e}")
        return {}

def get_user_teams() -> List[str]:
    """Get current user's team membership from env var"""
    teams_str = os.environ.get("DELEGATA_USER_TEAMS", "")
    if not teams_str:
        return []
    return [t.strip().lower() for t in teams_str.split(",") if t.strip()]

def user_can_access_agent(profile: 'AgentProfile', user_teams: Optional[List[str]] = None) -> bool:
    """Check if user has access to agent based on team membership"""
    if user_teams is None:
        user_teams = get_user_teams()
    
    # Public agents (no teams specified or visibility=public)
    if profile.visibility == "public" or not profile.teams:
        return True
    
    # Team-scoped agents
    if profile.visibility == "team":
        # No team membership = no access to team agents
        if not user_teams:
            return False
        # User must be in at least ONE of the agent's teams
        return any(team in profile.teams for team in user_teams)
    
    # Private agents (future)
    if profile.visibility == "private":
        return False
    
    # Default: public
    return True

def load_agent_profile(name: str) -> 'AgentProfile':
    """Load agent profile with team metadata"""
    from .paths import PATHS
    from .types import AgentProfile
    
    path = PATHS.agents / f"{name}.md"
    raw = path.read_text(encoding="utf-8")
    
    # Parse frontmatter (NEW)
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

def list_available_agents(user_teams: Optional[List[str]] = None) -> List[str]:
    """List all agents accessible to current user"""
    from .paths import PATHS
    
    if user_teams is None:
        user_teams = get_user_teams()
    
    available = []
    for agent_file in PATHS.agents.glob("*.md"):
        name = agent_file.stem
        try:
            profile = load_agent_profile(name)
            if user_can_access_agent(profile, user_teams):
                available.append(name)
        except Exception as e:
            # Skip malformed agents, log error
            print(f"Warning: Failed to load agent '{name}': {e}")
            continue
    
    return sorted(available)

def infer_agent_from_context(
    title: str, 
    body: str, 
    project: Optional[str] = None,
    user_teams: Optional[List[str]] = None
) -> Optional[str]:
    """
    Infer specialized agent from task content.
    Now filters by user team access.
    """
    if user_teams is None:
        user_teams = get_user_teams()
    
    text = f"{title}\n{body}".lower()
    
    # Try existing routing logic
    agent_name = _existing_routing_logic(text, project)
    
    if agent_name:
        # Verify user has access to inferred agent
        try:
            profile = load_agent_profile(agent_name)
            if user_can_access_agent(profile, user_teams):
                return agent_name
            else:
                # User doesn't have access, fall back to default
                print(f"Warning: Inferred agent '{agent_name}' not accessible to user (teams: {user_teams})")
                return None
        except Exception:
            return None
    
    return None

def _existing_routing_logic(text: str, project: Optional[str]) -> Optional[str]:
    """Existing keyword-based routing (unchanged)"""
    # Example Org specific routing
    if project == "example-org":
        if any(kw in text for kw in ["data-protection", "dpo", "data protection", "security questionnaire"]):
            return "example-org-privacy"
        if any(kw in text for kw in ["sow", "statement of work"]):
            return "example-org-sow"
        # ... rest of Example Org routing
    
    # Example Client specific routing
    if project == "example-client":
        if any(kw in text for kw in ["example-client compliance", "health-ministry", "data-protection", "healthcare compliance"]):
            return "example-client-compliance"
        if any(kw in text for kw in ["fhir", "hl7", "national health records"]):
            return "example-client-interop"
        # ... rest of Example Client routing
    
    return None
```

## Implementation (types.py)

```python
from dataclasses import dataclass, field
from typing import List, Optional, Literal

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
    # NEW FIELDS for team filtering
    teams: List[str] = field(default_factory=list)
    visibility: Literal["public", "team", "private"] = "public"
    tags: List[str] = field(default_factory=list)
```

## Implementation (cli.py)

```python
import click
from .agents import list_available_agents, get_user_teams, load_agent_profile

@click.command()
def agents():
    """List all agents accessible to current user"""
    user_teams = get_user_teams()
    agents = list_available_agents(user_teams)
    
    if not agents:
        click.echo("No agents available.")
        if not user_teams:
            click.echo("\nTip: Set DELEGATA_USER_TEAMS env var to access team-specific agents.")
            click.echo('Example: export DELEGATA_USER_TEAMS="example-client,compliance"')
        return
    
    click.echo(f"Available agents ({len(agents)}):")
    if user_teams:
        click.echo(f"Your teams: {', '.join(user_teams)}\n")
    else:
        click.echo("Your teams: (none) - showing public agents only\n")
    
    # Group by visibility
    public_agents = []
    team_agents = []
    
    for name in agents:
        try:
            profile = load_agent_profile(name)
            if profile.visibility == "team":
                team_agents.append(profile)
            else:
                public_agents.append(profile)
        except Exception:
            click.echo(f"  • {name} (error loading)")
    
    if team_agents:
        click.echo("Team Agents:")
        for profile in team_agents:
            teams_str = f"[{', '.join(profile.teams)}]"
            tags_str = f" #{', #'.join(profile.tags)}" if profile.tags else ""
            click.echo(f"  • {profile.name} {teams_str}{tags_str}")
        click.echo()
    
    if public_agents:
        click.echo("Public Agents:")
        for profile in public_agents:
            tags_str = f" #{', #'.join(profile.tags)}" if profile.tags else ""
            click.echo(f"  • {profile.name}{tags_str}")

@click.group()
def config():
    """Manage delegata configuration"""
    pass

@config.command()
def teams():
    """List user's team memberships"""
    user_teams = get_user_teams()
    if not user_teams:
        click.echo("No team memberships configured.")
        click.echo("\nTo join teams, set DELEGATA_USER_TEAMS environment variable:")
        click.echo('  export DELEGATA_USER_TEAMS="example-client,compliance"')
        click.echo("\nAvailable teams:")
        click.echo("  • example-client - Example Client EHR platform")
        click.echo("  • example-org - Example Org workflow automation")
        click.echo("  • compliance - Compliance/DPO work")
        click.echo("  • security - Security audits")
        click.echo("  • finance - Fundraising materials")
        return
    
    click.echo(f"Your team memberships ({len(user_teams)}):")
    for team in user_teams:
        click.echo(f"  • {team}")
    
    click.echo(f"\nTo modify, update DELEGATA_USER_TEAMS env var:")
    click.echo(f'  export DELEGATA_USER_TEAMS="{",".join(user_teams)}"')

# Add to main CLI
@click.group()
def cli():
    pass

cli.add_command(agents)
cli.add_command(config)
```

## Implementation (run.py)

```python
from .agents import load_agent_profile, user_can_access_agent, get_user_teams

def execute_task(task_id: str, dry_run: bool = False):
    """Execute task with agent access validation"""
    task = load_task(task_id)
    agent_name = task.frontmatter.agent
    
    # Load agent profile
    profile = load_agent_profile(agent_name)
    
    # NEW: Validate user has access to agent
    user_teams = get_user_teams()
    if not user_can_access_agent(profile, user_teams):
        teams_str = ', '.join(profile.teams) if profile.teams else '(unknown)'
        user_teams_str = ', '.join(user_teams) if user_teams else '(none)'
        
        raise PermissionError(
            f"Access denied: Agent '{agent_name}' requires team membership.\n"
            f"Agent teams: {teams_str}\n"
            f"Your teams: {user_teams_str}\n\n"
            f"To access this agent, add yourself to one of its teams:\n"
            f'  export DELEGATA_USER_TEAMS="{user_teams_str},{profile.teams[0]}"'
        )
    
    # Continue with existing execution logic...
```

## Usage Examples

### Example 1: Example Client Engineer
```bash
# Set team membership
export DELEGATA_USER_TEAMS="example-client"

# List agents (shows Example Client + public agents)
uv run delegata agents
# Output:
# Available agents (13):
# Your teams: example-client
#
# Team Agents:
#   • example-client-safety [example-client] #healthcare #patient-safety
#   • example-client-code [example-client] #nestjs #multi-tenant
#   • example-client-compliance [example-client, compliance] #healthcare #country-a #data-protection
#   • example-client-interop [example-client] #fhir #hl7 #interoperability
#   • security-auditor [example-client, example-org, security] #security #audit
#   • example-client-fundraising [example-client, finance] #fundraising #metrics
#
# Public Agents:
#   • code-default
#   • code-default-cloud
#   • cursor
#   • meta-planner
#   • ops-default
#   • research-default
#   • sow-generator

# Create Example Client task
echo "Fix national health records multi-tenant bug in example-api" | uv run delegata capture
uv run delegata triage
# Routes to: example-client-code

uv run delegata run
# Executes successfully (user has access to example-client-code)
```

### Example 2: Example Org Engineer
```bash
export DELEGATA_USER_TEAMS="example-org"

uv run delegata agents
# Output:
# Available agents (10):
# Your teams: example-org
#
# Team Agents:
#   • example-org-code [example-org] #example-app #python
#   • example-org-privacy [example-org, compliance] #data-protection #soc2
#   • example-org-fundraising [example-org, finance] #fundraising
#   • example-org-sow [example-org, sales] #sow #proposals
#   • example-org-workflow [example-org] #core-product
#   • security-auditor [example-client, example-org, security] #security
#
# Public Agents:
#   • code-default
#   • code-default-cloud
#   • cursor
#   • meta-planner
#   • ops-default
#   • research-default
#   • sow-generator

# Try to access Example Client agent (fails)
echo "Fix Example Client national health records bug" | uv run delegata capture
uv run delegata triage  # Routes to: example-client-code
uv run delegata run
# Error:
# Access denied: Agent 'example-client-code' requires team membership.
# Agent teams: example-client
# Your teams: example-org
#
# To access this agent, add yourself to one of its teams:
#   export DELEGATA_USER_TEAMS="example-org,example-client"
```

### Example 3: Compliance Officer (Multi-Team)
```bash
export DELEGATA_USER_TEAMS="example-client,example-org,compliance"

uv run delegata agents
# Shows ALL agents (both Example Client and Example Org team agents + public)

# Example Client compliance task
echo "Review data-protection compliance for Example Client" | uv run delegata capture
uv run delegata triage
# Routes to: example-client-compliance (project=example-client + keyword match)

# Example Org compliance task
echo "Review data-protection compliance for Example Org" | uv run delegata capture
uv run delegata triage
# Routes to: example-org-privacy (project=example-org + keyword match)

# Both execute successfully (user has access to both agents)
```

### Example 4: Contractor (No Teams)
```bash
unset DELEGATA_USER_TEAMS

uv run delegata agents
# Output:
# Available agents (7):
# Your teams: (none) - showing public agents only
#
# Public Agents:
#   • code-default
#   • code-default-cloud
#   • cursor
#   • meta-planner
#   • ops-default
#   • research-default
#   • sow-generator
#
# Tip: Set DELEGATA_USER_TEAMS env var to access team-specific agents.
# Example: export DELEGATA_USER_TEAMS="example-client,compliance"

# Try to access team agent (fails)
echo "Fix Example Client bug" | uv run delegata capture
uv run delegata triage  # Routes to: example-client-code
uv run delegata run
# Error:
# Access denied: Agent 'example-client-code' requires team membership.
# Agent teams: example-client
# Your teams: (none)
```

## Testing

### Unit Tests (test_agent_teams.py)
```python
import os
import pytest
from delegata.agents import (
    parse_agent_frontmatter,
    get_user_teams,
    user_can_access_agent,
    list_available_agents
)
from delegata.types import AgentProfile

def test_parse_agent_frontmatter_with_teams():
    raw = """---
teams: [example-client, compliance]
visibility: team
tags: [healthcare, country-a]
---
# Agent content"""
    
    fm = parse_agent_frontmatter(raw)
    assert fm["teams"] == ["example-client", "compliance"]
    assert fm["visibility"] == "team"
    assert fm["tags"] == ["healthcare", "country-a"]

def test_parse_agent_frontmatter_empty():
    raw = "# Agent without frontmatter"
    fm = parse_agent_frontmatter(raw)
    assert fm == {}

def test_get_user_teams_from_env():
    os.environ["DELEGATA_USER_TEAMS"] = "example-client,compliance"
    teams = get_user_teams()
    assert teams == ["example-client", "compliance"]
    
def test_get_user_teams_empty():
    os.environ.pop("DELEGATA_USER_TEAMS", None)
    teams = get_user_teams()
    assert teams == []

def test_public_agent_accessible_to_all():
    profile = AgentProfile(
        name="test",
        teams=[],
        visibility="public",
        # ... other required fields
    )
    
    assert user_can_access_agent(profile, user_teams=[])
    assert user_can_access_agent(profile, user_teams=["example-client"])
    assert user_can_access_agent(profile, user_teams=["example-org"])

def test_team_agent_accessible_to_member():
    profile = AgentProfile(
        name="test",
        teams=["example-client"],
        visibility="team",
    )
    
    assert user_can_access_agent(profile, user_teams=["example-client"])
    assert user_can_access_agent(profile, user_teams=["example-client", "compliance"])
    assert not user_can_access_agent(profile, user_teams=["example-org"])
    assert not user_can_access_agent(profile, user_teams=[])

def test_multi_team_agent():
    profile = AgentProfile(
        name="security-auditor",
        teams=["example-client", "example-org", "security"],
        visibility="team",
    )
    
    # Any ONE team membership grants access
    assert user_can_access_agent(profile, user_teams=["example-client"])
    assert user_can_access_agent(profile, user_teams=["example-org"])
    assert user_can_access_agent(profile, user_teams=["security"])
    assert user_can_access_agent(profile, user_teams=["example-client", "example-org"])
    assert not user_can_access_agent(profile, user_teams=["compliance"])
    assert not user_can_access_agent(profile, user_teams=[])
```

## Summary

This POC demonstrates:

1. **Frontmatter parsing** - YAML metadata in agent files
2. **Team filtering** - User access based on `DELEGATA_USER_TEAMS` env var
3. **Backward compatibility** - Agents without frontmatter are public
4. **CLI enhancements** - `delegata agents` shows filtered list with team badges
5. **Access control** - Runtime validation prevents unauthorized agent execution
6. **Clear error messages** - Helpful guidance when access denied

**Next steps:**
1. Implement core functionality in `delegata/agents.py` and `delegata/types.py`
2. Add frontmatter to all 18 agents (team-scoped vs public)
3. Update CLI commands (`agents`, `config teams`)
4. Add unit tests
5. Update documentation

This provides a production-ready foundation for team-based agent filtering with minimal infrastructure overhead.
