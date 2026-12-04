"""CLI behaviours surfaced by the README fresh-install walkthrough."""

import shutil
from pathlib import Path

from click.testing import CliRunner
from delegata.cli.main import main as cli_main
from delegata.home import init_home
from delegata.markdown import write_task_file
from delegata.paths import PATHS, REPO_ROOT
from tests.conftest import make_task


def test_credentials_set_without_tty_fails_clearly(tmp_paths, monkeypatch):
    runner = CliRunner()
    # CliRunner does not provide a TTY by default.
    result = runner.invoke(cli_main, ["config", "credentials", "set", "GEMINI_API_KEY"])
    assert result.exit_code != 0
    assert "no interactive terminal" in result.output
    assert "export GEMINI_API_KEY" in result.output
    assert ".env" in result.output
    assert "GetPassWarning" not in result.output
    assert "Aborted!" not in result.output


def test_credentials_set_with_value_noninteractive(tmp_paths, monkeypatch):
    monkeypatch.setattr(
        "delegata.cli.commands.config.is_keyring_available", lambda: False
    )
    # Placeholder is intentionally not a real Gemini key shape; skip format gate.
    monkeypatch.setattr("delegata.config.validate_key_format", lambda key, value: True)
    runner = CliRunner()
    result = runner.invoke(
        cli_main,
        ["config", "credentials", "set", "GEMINI_API_KEY", "test-gemini-key"],
        input="",
    )
    assert result.exit_code == 0, result.output
    assert "GEMINI_API_KEY" in result.output
    env_file = PATHS.home / ".env"
    assert env_file.is_file()
    assert "GEMINI_API_KEY=test-gemini-key" in env_file.read_text()


def test_doctor_flags_stuck_running_task(tmp_paths):
    task = make_task(task_id="stuck-run", status="running")
    write_task_file(
        PATHS.work / f"{task.frontmatter.id}.md", task.frontmatter, task.body
    )

    runner = CliRunner()
    result = runner.invoke(cli_main, ["doctor"])
    assert result.exit_code == 1
    assert "stuck in running" in result.output
    assert "stuck-run" in result.output


def test_doctor_warns_blocked_tasks_without_failing(tmp_paths, monkeypatch):
    """Blocked tasks surface as a warning; they do not change exit-code semantics."""
    init_home()
    shutil.copy(REPO_ROOT / "policies" / "rules.yaml", PATHS.policies / "rules.yaml")
    (PATHS.projects / "registry.yaml").write_text(
        "projects:\n"
        f"  demo:\n    repo: {Path.cwd().resolve()}\n"
        "    default_agent: code-default\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(
        "delegata.cli.commands.doctor.get_available_engines",
        lambda: ["gemini"],
    )

    task = make_task(
        task_id="blk-reason",
        status="blocked",
        last_error="Rejected: output missed the brief",
        # Skip agent-profile existence check (redirected agents/ is empty).
        ephemeral_spec={"role": "tester"},
    )
    write_task_file(
        PATHS.work / f"{task.frontmatter.id}.md", task.frontmatter, task.body
    )

    runner = CliRunner()
    result = runner.invoke(cli_main, ["doctor"])
    assert "⚠ Blocked tasks" in result.output
    assert "blk-reason" in result.output
    assert "Rejected: output missed the brief" in result.output
    assert "No blocked tasks" not in result.output
    # Warn-only: healthy install + blocked task still exits 0.
    assert result.exit_code == 0, result.output
    assert "All checks passed." in result.output
