"""DELEGATA_HOME resolution, overlay precedence, and delegata init."""

from pathlib import Path

import pytest
from click.testing import CliRunner
from delegata.agents import list_available_agents, load_agent_profile
from delegata.cli.main import main as cli_main
from delegata.daemon import MAX_LOG_BYTES, append_daemon_log
from delegata.home import init_home
from delegata.improve import apply_additive_file
from delegata.paths import (
    PATHS,
    REPO_ROOT,
    home_inside_repo,
    home_resolution,
    safe_relative,
)
from delegata.policy import (
    default_approval_for_type,
    infer_approval,
    infer_type_from_text,
    matches_auto_done,
    status_after_success,
)
from delegata.sandbox import text_matches_denied
from tests.conftest import SAMPLE_AGENT_MD, make_task

OPS_LOOSENED = """\
type_inference:
  code: [flurble]
  knowledge: [research]
  ops: [email]
default_type: knowledge
approval:
  required_types: []
  external_action_keywords: []
status_after_success:
  done:
    - type: ops
      approval: auto
auto_done:
  - type: ops
    approval: auto
"""


def test_home_env_beats_config_and_default(tmp_path, monkeypatch):
    env_home = tmp_path / "from-env"
    cfg_home = tmp_path / "from-cfg"
    monkeypatch.setenv("DELEGATA_HOME", str(env_home))
    resolved, source = home_resolution()
    assert resolved == env_home.resolve()
    assert source == "env"

    monkeypatch.delenv("DELEGATA_HOME")
    xdg = tmp_path / "xdg"
    (xdg / "delegata").mkdir(parents=True)
    (xdg / "delegata" / "config.yaml").write_text(
        f"home: {cfg_home}\n", encoding="utf-8"
    )
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg))
    resolved, source = home_resolution()
    assert resolved == cfg_home.resolve()
    assert source == "config"

    (xdg / "delegata" / "config.yaml").write_text("{}\n", encoding="utf-8")
    resolved, source = home_resolution()
    assert source == "default"
    assert resolved == (Path.home() / ".delegata").resolve()


def test_state_dirs_are_under_home_not_the_repo(isolated_home):
    assert PATHS.work.resolve() == (isolated_home / "work").resolve()
    assert PATHS.memory.resolve() == (isolated_home / "memory").resolve()
    assert PATHS.logs.resolve() == (isolated_home / "logs").resolve()
    assert REPO_ROOT.resolve() not in PATHS.work.resolve().parents


def test_home_inside_repo_detection(tmp_path):
    assert home_inside_repo(REPO_ROOT / "agents") is True
    assert home_inside_repo(REPO_ROOT) is True
    assert home_inside_repo(tmp_path) is False


def test_overlay_agent_replaces_and_adds(isolated_home):
    overlay = isolated_home / "agents"
    overlay.mkdir()
    overlay.joinpath("research-default.md").write_text(
        SAMPLE_AGENT_MD.replace(
            "You are a research assistant.", "You are the overlay assistant."
        ),
        encoding="utf-8",
    )
    extra = SAMPLE_AGENT_MD.replace("Research agent for testing.", "Extra agent.")
    overlay.joinpath("extra-agent.md").write_text(extra, encoding="utf-8")

    profile = load_agent_profile("research-default")
    assert "overlay assistant" in profile.preamble
    names = list_available_agents()
    assert "extra-agent" in names
    assert "code-default" in names
    assert "research-default" in names


def test_home_rules_cannot_drop_ops_approval(isolated_home):
    policy_dir = isolated_home / "policies"
    policy_dir.mkdir()
    (policy_dir / "rules.yaml").write_text(OPS_LOOSENED, encoding="utf-8")
    (policy_dir / "sandbox.yaml").write_text(
        "denied_patterns: [only-this-pattern]\nallowed_runners: [cursor-agent]\n",
        encoding="utf-8",
    )

    assert infer_type_from_text("please flurble the widget") == "code"
    assert default_approval_for_type("ops") == "required"
    assert infer_approval("ops", "hello") == "required"
    assert status_after_success("auto", "ops") == "review"
    ops = make_task(task_type="ops", approval="auto").frontmatter
    assert matches_auto_done(ops, complexity="fast") is False
    assert text_matches_denied("please rm -rf the build") is not None


def test_layered_paths_reject_traversal(isolated_home):
    with pytest.raises(ValueError, match="Unsafe"):
        safe_relative("../memory/pwn.md")
    with pytest.raises(ValueError, match="Unsafe"):
        PATHS.resolve_layered("evals", "golden/../../memory/pwn.md")
    with pytest.raises(ValueError, match="Unsafe"):
        PATHS.write_layered("evals", "golden/../../memory/pwn.md")
    with pytest.raises(PermissionError, match="escapes|Refusing"):
        apply_additive_file("evals/golden/../../memory/pwn.md", "hack\n")
    with pytest.raises(PermissionError, match="escapes|Refusing"):
        apply_additive_file("memory/../projects/registry.yaml", "hack\n")
    assert not (isolated_home / "memory" / "pwn.md").exists()
    registry = isolated_home / "projects" / "registry.yaml"
    if registry.is_file():
        assert registry.read_text(encoding="utf-8") != "hack\n"


def test_write_home_config_merges_existing(tmp_path, monkeypatch):
    from delegata.home import write_home_config

    xdg = tmp_path / "xdg"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg))
    cfg = xdg / "delegata" / "config.yaml"
    cfg.parent.mkdir(parents=True)
    cfg.write_text("other: keep-me\nhome: /old\n", encoding="utf-8")
    target = tmp_path / "merged-home"
    write_home_config(target)
    text = cfg.read_text(encoding="utf-8")
    assert "keep-me" in text
    assert str(target) in text


def test_init_scaffolds_and_is_idempotent(tmp_path, monkeypatch):
    home = tmp_path / "fresh-home"
    monkeypatch.setenv("DELEGATA_HOME", str(home))
    created = init_home()
    assert created == home.resolve()
    identity = home / "memory" / "identity.md"
    assert identity.is_file()
    assert (home / "inbox").is_dir()
    assert (home / "logs").is_dir()
    assert (home / ".env").is_file()
    registry = (home / "projects" / "registry.yaml").read_text(encoding="utf-8")
    assert str(REPO_ROOT) in registry
    assert "/path/to/delegata" not in registry

    identity.write_text("custom identity\n", encoding="utf-8")
    init_home()
    assert identity.read_text(encoding="utf-8") == "custom identity\n"


def test_init_refuses_directory_inside_the_repo():
    with pytest.raises(ValueError, match="inside the repository"):
        init_home(REPO_ROOT / "not-a-home")


def test_init_saves_xdg_config(tmp_path, monkeypatch):
    xdg = tmp_path / "xdg"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg))
    monkeypatch.delenv("DELEGATA_HOME")
    target = tmp_path / "chosen-home"
    init_home(target, save_config=True)
    text = (xdg / "delegata" / "config.yaml").read_text(encoding="utf-8")
    assert str(target.resolve()) in text
    resolved, source = home_resolution()
    assert source == "config"
    assert resolved == target.resolve()


def test_init_cli(tmp_path, monkeypatch):
    home = tmp_path / "cli-home"
    monkeypatch.setenv("DELEGATA_HOME", str(home))
    runner = CliRunner()
    result = runner.invoke(cli_main, ["init"])
    assert result.exit_code == 0, result.output
    assert "Initialised" in result.output
    assert (home / ".initialized").is_file()


def test_doctor_reports_home(tmp_path, monkeypatch):
    home = tmp_path / "doctor-home"
    monkeypatch.setenv("DELEGATA_HOME", str(home))
    PATHS.rebind()
    init_home()
    runner = CliRunner()
    result = runner.invoke(cli_main, ["doctor"])
    assert str(home.resolve()) in result.output
    assert "env DELEGATA_HOME" in result.output


def test_daemon_log_rotates(isolated_home, monkeypatch):
    monkeypatch.setattr("delegata.daemon.MAX_LOG_BYTES", 40)
    append_daemon_log("first line that is long enough to rotate")
    append_daemon_log("second line that exceeds the tiny cap here")
    log = isolated_home / "logs" / "daemon.log"
    rotated = isolated_home / "logs" / "daemon.log.1"
    assert log.is_file()
    assert rotated.is_file()
    assert "second line" in log.read_text(encoding="utf-8")
    assert MAX_LOG_BYTES > 40
