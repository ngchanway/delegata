"""Tests for agent profile parsing, access control, and routing (delegata/agents.py)."""

import pytest
from delegata.agents import (
    default_agent_for_type,
    extract_section,
    get_user_teams,
    infer_agent_from_context,
    load_agent_profile,
    parse_agent_frontmatter,
    parse_runtime_block,
    resolve_cwd,
    user_can_access_agent,
)
from delegata.paths import defaults_root
from tests.conftest import make_profile


def test_parse_agent_frontmatter():
    raw = "---\nteams: [example-client]\nvisibility: team\n---\n# Agent\n"
    fm = parse_agent_frontmatter(raw)
    assert fm == {"teams": ["example-client"], "visibility": "team"}

    assert parse_agent_frontmatter("# No frontmatter") == {}


def test_get_user_teams(monkeypatch):
    monkeypatch.setenv("DELEGATA_USER_TEAMS", "example-client, compliance")
    assert get_user_teams() == ["example-client", "compliance"]

    monkeypatch.delenv("DELEGATA_USER_TEAMS")
    assert get_user_teams() == []


def test_public_agent_always_accessible():
    profile = make_profile(visibility="public")
    assert user_can_access_agent(profile, []) is True
    assert user_can_access_agent(profile, ["any-team"]) is True


def test_team_agent_requires_membership():
    profile = make_profile(visibility="team", teams=["example-client"])
    assert user_can_access_agent(profile, []) is False
    assert user_can_access_agent(profile, ["compliance"]) is False
    assert user_can_access_agent(profile, ["example-client"]) is True
    assert user_can_access_agent(profile, ["compliance", "example-client"]) is True


def test_private_agent_never_accessible():
    profile = make_profile(visibility="private", teams=["example-client"])
    assert user_can_access_agent(profile, ["example-client"]) is False


def test_default_agent_for_type():
    assert default_agent_for_type("code") == "code-default"
    assert default_agent_for_type("knowledge") == "research-default"
    assert default_agent_for_type("ops") == "ops-default"
    # Unknown type falls back to research
    assert default_agent_for_type("unknown") == "research-default"


def test_project_agent_overrides():
    assert default_agent_for_type("code", project="example-org") == "code-default-cloud"
    assert default_agent_for_type("code", project="example-client") == "code-default"
    assert default_agent_for_type("code", project="unknown-project") == "code-default"


def test_infer_agent_from_context():
    assert (
        infer_agent_from_context(
            "Create SOW", "statement of work for client", "example-org"
        )
        == "sow-generator"
    )
    assert (
        infer_agent_from_context("Security audit", "owasp review of the API", None)
        == "security-auditor"
    )
    assert (
        infer_agent_from_context("Generate SOW", "for a client", None)
        == "sow-generator"
    )
    assert infer_agent_from_context("Fix bug", "in parser", None) is None


def test_extract_section():
    content = "## Role\n\nEngineer\n\n## Runtime\n\nruntime: local\n"
    assert extract_section(content, "Role") == "Engineer"
    assert extract_section(content, "Runtime") == "runtime: local"
    assert extract_section(content, "Missing") == ""


def test_parse_runtime_block():
    section = (
        "```yaml\nruntime: cloud\ncwd: ${task.repo}\nmodel: opus\nengine: claude\n```"
    )
    parsed = parse_runtime_block(section)
    assert parsed["runtime"] == "cloud"
    assert parsed["cwd"] == "${task.repo}"
    assert parsed["model"] == "opus"
    assert parsed["engine"] == "claude"


def test_parse_runtime_block_defaults():
    parsed = parse_runtime_block("")
    assert parsed["runtime"] == "advisory"
    assert parsed["cwd"] is None
    assert parsed["model"] == "composer-2"


def test_parse_runtime_block_local():
    parsed = parse_runtime_block("runtime: local\ncwd: ${task.repo}")
    assert parsed["runtime"] == "local"


def test_load_agent_profile(tmp_paths, sample_agent):
    profile = load_agent_profile(sample_agent)
    assert profile.name == "research-default"
    assert "research assistant" in profile.preamble
    assert profile.runtime == "advisory"
    assert profile.engine == "claude"
    assert profile.model == "composer-2"
    assert profile.output_contract == "Return a summary."
    assert profile.visibility == "public"


def test_resolve_cwd():
    # ${task.repo} interpolation
    profile = make_profile(cwd="${task.repo}")
    assert resolve_cwd(profile, "/tmp/my-repo") == "/tmp/my-repo"
    with pytest.raises(ValueError):
        resolve_cwd(profile, None)

    # ${DELEGATA_ROOT} interpolation
    profile = make_profile(cwd="${DELEGATA_ROOT}")
    assert resolve_cwd(profile) == str(defaults_root())

    # Literal cwd passthrough; default is repo root
    assert resolve_cwd(make_profile(cwd="/opt/x")) == "/opt/x"
    assert resolve_cwd(make_profile(cwd=None)) == str(defaults_root())
