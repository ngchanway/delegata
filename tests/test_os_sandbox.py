"""OS-level sandbox (sandbox.mode: os): policy, wrappers, doctor, fail-closed."""

from __future__ import annotations

import asyncio
import os
import platform
import shutil
import stat
import subprocess
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
import yaml
from click.testing import CliRunner
from delegata.cli.main import main as cli_main
from delegata.engines.local import LocalAgentEngine
from delegata.sandbox import (
    SandboxConfigError,
    SandboxPolicy,
    SandboxUnavailableError,
    build_bwrap_command,
    build_sandbox_exec_command,
    bwrap_probe_usable,
    command_violates_sandbox,
    escape_seatbelt_string,
    generate_seatbelt_profile,
    load_sandbox_policy,
    os_sandbox_wrapper_info,
    scrubbed_environ,
    validate_sandbox_policy,
    wrap_local_runner_command,
)
from tests.conftest import make_profile, make_task

# --- helpers ------------------------------------------------------------------


def write_sandbox(tmp_paths: Path, content: str | dict[str, object]) -> Path:
    path = tmp_paths / "policies" / "sandbox.yaml"
    if isinstance(content, dict):
        path.write_text(yaml.safe_dump(content), encoding="utf-8")
    else:
        path.write_text(content, encoding="utf-8")
    return path


def write_runner(tmp_path: Path, name: str, script: str) -> str:
    path = tmp_path / name
    path.write_text(script, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return str(path)


# --- policy loading & validation ----------------------------------------------


def test_load_defaults_when_sandbox_yaml_missing(tmp_paths):
    policy = load_sandbox_policy()
    assert policy.mode == "none"
    assert policy.allow_network is False
    assert "cursor-agent" in policy.allowed_runners


def test_load_mode_none_explicit(tmp_paths):
    write_sandbox(
        tmp_paths,
        {
            "mode": "none",
            "allowed_runners": ["cursor-agent"],
            "denied_patterns": ["rm -rf"],
        },
    )
    policy = load_sandbox_policy()
    assert policy.mode == "none"
    assert policy.allow_network is False


def test_load_mode_os_and_allow_network(tmp_paths):
    write_sandbox(
        tmp_paths,
        {
            "mode": "os",
            "allow_network": True,
            "allowed_runners": ["cursor-agent"],
        },
    )
    policy = load_sandbox_policy()
    assert policy.mode == "os"
    assert policy.allow_network is True


def test_load_mode_os_defaults_network_off(tmp_paths):
    write_sandbox(tmp_paths, {"mode": "os", "allowed_runners": ["mock-runner.sh"]})
    policy = load_sandbox_policy()
    assert policy.mode == "os"
    assert policy.allow_network is False


def test_invalid_mode_fails_closed(tmp_paths):
    write_sandbox(tmp_paths, {"mode": "permissive", "allowed_runners": ["x"]})
    with pytest.raises(SandboxConfigError, match="sandbox.mode"):
        load_sandbox_policy()


def test_empty_sandbox_yaml_fails_closed(tmp_paths):
    write_sandbox(tmp_paths, "")
    with pytest.raises(SandboxConfigError, match="empty or null"):
        load_sandbox_policy()


def test_comment_only_sandbox_yaml_fails_closed(tmp_paths):
    write_sandbox(tmp_paths, "# just a comment\n# mode intentionally absent\n")
    with pytest.raises(SandboxConfigError, match="empty or null"):
        load_sandbox_policy()


def test_explicit_mode_null_fails_closed(tmp_paths):
    write_sandbox(tmp_paths, "mode:\nallowed_runners: [cursor-agent]\n")
    with pytest.raises(SandboxConfigError, match="sandbox.mode"):
        load_sandbox_policy()


def test_omitted_mode_key_defaults_to_none(tmp_paths):
    write_sandbox(tmp_paths, {"allowed_runners": ["cursor-agent"]})
    policy = load_sandbox_policy()
    assert policy.mode == "none"


def test_broken_yaml_fails_closed(tmp_paths):
    write_sandbox(tmp_paths, "mode: [\n  not: valid\n")
    with pytest.raises(SandboxConfigError, match="not valid YAML"):
        load_sandbox_policy()


def test_non_mapping_yaml_fails_closed(tmp_paths):
    write_sandbox(tmp_paths, "- just\n- a\n- list\n")
    with pytest.raises(SandboxConfigError, match="YAML mapping"):
        load_sandbox_policy()


def test_unreadable_sandbox_yaml_fails_closed(tmp_paths, monkeypatch):
    path = write_sandbox(tmp_paths, {"mode": "none"})
    original = Path.read_text

    def boom(self: Path, *args, **kwargs):
        if self.resolve() == path.resolve():
            raise PermissionError("denied")
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", boom)
    with pytest.raises(SandboxConfigError, match="Unable to read"):
        load_sandbox_policy()


def test_allow_network_must_be_bool(tmp_paths):
    write_sandbox(tmp_paths, {"mode": "os", "allow_network": "yes"})
    with pytest.raises(SandboxConfigError, match="allow_network"):
        load_sandbox_policy()


def test_validate_sandbox_policy_reports_invalid_mode(tmp_paths):
    write_sandbox(tmp_paths, {"mode": "weird"})
    problems = validate_sandbox_policy()
    assert problems
    assert "mode" in problems[0]


def test_validate_sandbox_policy_ok(tmp_paths):
    write_sandbox(tmp_paths, {"mode": "os", "allow_network": False})
    assert validate_sandbox_policy() == []


def test_policy_validate_cli_includes_sandbox(tmp_paths):
    shutil.copy(
        Path(__file__).resolve().parents[1] / "policies" / "rules.yaml",
        tmp_paths / "policies" / "rules.yaml",
    )
    write_sandbox(tmp_paths, {"mode": "none"})
    result = CliRunner().invoke(cli_main, ["policy", "validate"])
    assert result.exit_code == 0, result.output
    assert "Sandbox policy valid" in result.output


def test_policy_validate_cli_fails_on_bad_sandbox(tmp_paths):
    shutil.copy(
        Path(__file__).resolve().parents[1] / "policies" / "rules.yaml",
        tmp_paths / "policies" / "rules.yaml",
    )
    write_sandbox(tmp_paths, {"mode": "nope"})
    result = CliRunner().invoke(cli_main, ["policy", "validate"])
    assert result.exit_code == 1
    assert "sandbox.mode" in result.output


# --- seatbelt / bwrap construction --------------------------------------------


def test_escape_seatbelt_string_quotes_and_backslashes():
    raw = '/tmp/repo with "quotes" and \\backslashes\\'
    escaped = escape_seatbelt_string(raw)
    assert escaped.startswith('"') and escaped.endswith('"')
    assert '\\"' in escaped
    assert "\\\\" in escaped
    # The dangerous quote is escaped — cannot close the SBPL string early.
    assert escaped.count('"') == 2 + raw.count('"')


def test_escape_seatbelt_control_characters():
    escaped = escape_seatbelt_string("a\nb\rc\td\x01e")
    assert "\\n" in escaped
    assert "\\r" in escaped
    assert "\\t" in escaped
    assert "\\x01" in escaped


def test_generate_seatbelt_profile_write_roots_and_network():
    repo = Path("/tmp/my repo/with spaces")
    temp = Path('/tmp/t"emp')
    profile = generate_seatbelt_profile(repo, temp, allow_network=False)
    assert "(version 1)" in profile
    assert "(deny file-write*)" in profile
    assert "(deny network*)" in profile
    assert '(literal "/dev/null")' in profile
    assert '(literal "/dev/zero")' in profile
    assert '(literal "/dev/tty")' in profile
    assert escape_seatbelt_string(str(repo.resolve())) in profile
    assert escape_seatbelt_string(str(temp.resolve())) in profile

    open_net = generate_seatbelt_profile(repo, temp, allow_network=True)
    assert "(deny network*)" not in open_net


def test_build_bwrap_command_confinement_flags(tmp_path):
    repo = tmp_path / "repo"
    temp = tmp_path / "temp"
    repo.mkdir()
    temp.mkdir()
    argv = ["mock-runner.sh", "do work"]
    cmd = build_bwrap_command(
        argv,
        repo_dir=repo,
        temp_dir=temp,
        allow_network=False,
        bwrap_path="/usr/bin/bwrap",
    )
    assert cmd[0] == "/usr/bin/bwrap"
    assert "--die-with-parent" in cmd
    assert "--new-session" in cmd
    assert "--unshare-pid" in cmd
    assert "--unshare-ipc" in cmd
    assert "--unshare-net" in cmd
    assert "--ro-bind" in cmd
    assert "--tmpfs" in cmd
    assert "--" in cmd
    # RW binds for repo and temp
    repo_s = str(repo.resolve())
    temp_s = str(temp.resolve())
    assert cmd[cmd.index("--bind") + 1] == repo_s or repo_s in cmd
    assert temp_s in cmd
    assert cmd[cmd.index("--") + 1 :] == argv

    with_net = build_bwrap_command(
        argv, repo_dir=repo, temp_dir=temp, allow_network=True
    )
    assert "--unshare-net" not in with_net
    assert with_net[with_net.index("--") + 1 :] == argv


def test_build_sandbox_exec_command_embeds_profile(tmp_path):
    repo = tmp_path / "repo"
    temp = tmp_path / "temp"
    repo.mkdir()
    temp.mkdir()
    cmd = build_sandbox_exec_command(
        ["runner", "p"],
        repo_dir=repo,
        temp_dir=temp,
        allow_network=False,
        sandbox_exec_path="/usr/bin/sandbox-exec",
    )
    assert cmd[0] == "/usr/bin/sandbox-exec"
    assert cmd[1] == "-p"
    assert "(deny network*)" in cmd[2]
    assert cmd[3:] == ["runner", "p"]


def test_scrubbed_environ_drops_secrets(tmp_path):
    temp = tmp_path / "sand"
    temp.mkdir()
    base = {
        "PATH": "/usr/bin:/bin",
        "LANG": "C.UTF-8",
        "HOME": "/home/user",
        "OPENAI_API_KEY": "sk-secret",
        "ANTHROPIC_API_KEY": "sk-ant",
        "GEMINI_API_KEY": "gem",
        "TELEGRAM_BOT_TOKEN": "123:abc",
        "AWS_BEARER_TOKEN_BEDROCK": "tok",
        "DELEGATA_LOCAL_RUNNER": "should-drop",
        "MY_CUSTOM_TOKEN": "also-drop",
        "TERM": "xterm",
    }
    env = scrubbed_environ(temp_dir=temp, base=base)
    assert env["PATH"] == "/usr/bin:/bin"
    assert env["LANG"] == "C.UTF-8"
    assert env["TERM"] == "xterm"
    assert env["HOME"] == str(temp.resolve())
    assert env["TMPDIR"] == str(temp.resolve())
    for key in (
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
        "GEMINI_API_KEY",
        "TELEGRAM_BOT_TOKEN",
        "AWS_BEARER_TOKEN_BEDROCK",
        "DELEGATA_LOCAL_RUNNER",
        "MY_CUSTOM_TOKEN",
    ):
        assert key not in env


# --- wrap + fail-closed execution ---------------------------------------------


def test_wrap_none_returns_argv_unchanged(tmp_path):
    argv = ["cursor-agent", "-p", "hi"]
    policy = SandboxPolicy(mode="none")
    assert (
        wrap_local_runner_command(
            argv, repo_dir=tmp_path, temp_dir=tmp_path, policy=policy
        )
        == argv
    )


def test_wrap_os_unsupported_platform_raises(tmp_path, monkeypatch):
    monkeypatch.setattr("delegata.sandbox.platform.system", lambda: "Windows")
    policy = SandboxPolicy(mode="os")
    with pytest.raises(SandboxUnavailableError, match="not supported"):
        wrap_local_runner_command(
            ["runner"], repo_dir=tmp_path, temp_dir=tmp_path, policy=policy
        )


def test_wrap_os_missing_bwrap_raises(tmp_path, monkeypatch):
    monkeypatch.setattr("delegata.sandbox.platform.system", lambda: "Linux")
    monkeypatch.setattr("delegata.sandbox.shutil.which", lambda _name: None)
    policy = SandboxPolicy(mode="os")
    with pytest.raises(SandboxUnavailableError, match="bwrap"):
        wrap_local_runner_command(
            ["runner"], repo_dir=tmp_path, temp_dir=tmp_path, policy=policy
        )


def test_wrap_os_missing_sandbox_exec_raises(tmp_path, monkeypatch):
    monkeypatch.setattr("delegata.sandbox.platform.system", lambda: "Darwin")
    monkeypatch.setattr("delegata.sandbox.os.access", lambda *_a, **_k: False)
    policy = SandboxPolicy(mode="os")
    with pytest.raises(SandboxUnavailableError, match="sandbox-exec"):
        wrap_local_runner_command(
            ["runner"], repo_dir=tmp_path, temp_dir=tmp_path, policy=policy
        )


def test_wrap_os_linux_uses_bwrap(tmp_path, monkeypatch):
    monkeypatch.setattr("delegata.sandbox.platform.system", lambda: "Linux")
    monkeypatch.setattr("delegata.sandbox.shutil.which", lambda _name: "/usr/bin/bwrap")
    repo = tmp_path / "repo"
    temp = tmp_path / "temp"
    repo.mkdir()
    temp.mkdir()
    policy = SandboxPolicy(mode="os", allow_network=False)
    cmd = wrap_local_runner_command(
        ["mock-runner.sh", "x"], repo_dir=repo, temp_dir=temp, policy=policy
    )
    assert cmd[0] == "/usr/bin/bwrap"
    assert "--unshare-pid" in cmd
    assert "--unshare-ipc" in cmd
    assert "--unshare-net" in cmd
    assert cmd[cmd.index("--") + 1 :] == ["mock-runner.sh", "x"]


@pytest.mark.asyncio
async def test_local_engine_os_mode_missing_wrapper_never_executes(
    tmp_paths, tmp_path, monkeypatch
):
    write_sandbox(
        tmp_paths,
        {
            "mode": "os",
            "allowed_runners": ["mock-runner.sh"],
            "denied_patterns": ["rm -rf"],
        },
    )
    runner = write_runner(tmp_path, "mock-runner.sh", "#!/bin/bash\necho hi\n")
    monkeypatch.setenv("DELEGATA_LOCAL_RUNNER", runner)
    monkeypatch.setattr("delegata.sandbox.platform.system", lambda: "Linux")
    monkeypatch.setattr("delegata.sandbox.shutil.which", lambda _name: None)

    repo = tmp_path / "repo"
    repo.mkdir()
    engine = LocalAgentEngine()
    task = make_task(task_id="t-os-miss", task_type="code", repo=str(repo))
    profile = make_profile(runtime="local", cwd="${task.repo}")

    with patch(
        "delegata.engines.local.asyncio.create_subprocess_exec",
        new_callable=AsyncMock,
    ) as mock_exec:
        result = await engine.run(task, profile, "prompt")
        mock_exec.assert_not_called()

    assert result["status"] == "error"
    assert result["error"] is not None
    assert "bwrap" in result["error"]
    assert "unconfined" in result["error"]


@pytest.mark.asyncio
async def test_local_engine_broken_policy_never_executes(
    tmp_paths, tmp_path, monkeypatch
):
    write_sandbox(tmp_paths, "mode: [[[")
    monkeypatch.setenv("DELEGATA_LOCAL_RUNNER", "cursor-agent -p {prompt}")
    repo = tmp_path / "repo"
    repo.mkdir()
    engine = LocalAgentEngine()
    task = make_task(task_id="t-bad-pol", task_type="code", repo=str(repo))
    profile = make_profile(runtime="local", cwd="${task.repo}")

    with patch(
        "delegata.engines.local.asyncio.create_subprocess_exec",
        new_callable=AsyncMock,
    ) as mock_exec:
        result = await engine.run(task, profile, "prompt")
        mock_exec.assert_not_called()

    assert result["status"] == "error"
    assert result["error"] is not None
    assert "fail closed" in result["error"].lower() or "YAML" in result["error"]


@pytest.mark.asyncio
async def test_local_engine_os_mode_still_enforces_allowlist(
    tmp_paths, tmp_path, monkeypatch
):
    """Defence in depth: allowed_runners + denied_patterns apply in os mode."""
    write_sandbox(
        tmp_paths,
        {
            "mode": "os",
            "allowed_runners": ["mock-runner.sh"],
            "denied_patterns": ["rm -rf"],
        },
    )
    # Pretend bwrap exists so a missing wrapper is not the failure mode.
    monkeypatch.setattr("delegata.sandbox.platform.system", lambda: "Linux")
    monkeypatch.setattr("delegata.sandbox.shutil.which", lambda _name: "/usr/bin/bwrap")
    monkeypatch.setenv("DELEGATA_LOCAL_RUNNER", "rm -rf {prompt}")

    repo = tmp_path / "repo"
    repo.mkdir()
    engine = LocalAgentEngine()
    task = make_task(task_id="t-deny", task_type="code", repo=str(repo))
    profile = make_profile(runtime="local", cwd="${task.repo}")

    with patch(
        "delegata.engines.local.asyncio.create_subprocess_exec",
        new_callable=AsyncMock,
    ) as mock_exec:
        result = await engine.run(task, profile, "prompt")
        mock_exec.assert_not_called()

    assert result["status"] == "error"
    assert result["error"] is not None
    assert "Sandbox violation" in result["error"]


def test_denied_patterns_still_merge_in_os_mode(tmp_paths):
    write_sandbox(
        tmp_paths,
        {
            "mode": "os",
            "allowed_runners": ["mock-runner.sh"],
            "denied_patterns": ["custom-danger"],
        },
    )
    policy = load_sandbox_policy()
    assert policy.mode == "os"
    assert command_violates_sandbox(["evil-bin"], policy) is not None
    assert command_violates_sandbox(["mock-runner.sh", "rm -rf /"], policy) is not None
    assert (
        command_violates_sandbox(["mock-runner.sh", "custom-danger now"], policy)
        is not None
    )
    assert command_violates_sandbox(["mock-runner.sh", "ok"], policy) is None


@pytest.mark.asyncio
async def test_local_engine_os_mode_passes_scrubbed_env_and_wrapper(
    tmp_paths, tmp_path, monkeypatch
):
    write_sandbox(
        tmp_paths,
        {
            "mode": "os",
            "allowed_runners": ["mock-runner.sh"],
            "denied_patterns": ["rm -rf"],
        },
    )
    runner = write_runner(tmp_path, "mock-runner.sh", "#!/bin/bash\necho ran\n")
    monkeypatch.setenv("DELEGATA_LOCAL_RUNNER", runner)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-should-not-leak")
    monkeypatch.setattr("delegata.sandbox.platform.system", lambda: "Linux")
    monkeypatch.setattr("delegata.sandbox.shutil.which", lambda _name: "/usr/bin/bwrap")

    repo = tmp_path / "repo"
    repo.mkdir()

    proc = AsyncMock()
    proc.communicate = AsyncMock(return_value=(b"ran\n", b""))
    proc.returncode = 0

    engine = LocalAgentEngine()
    task = make_task(task_id="t-os-env", task_type="code", repo=str(repo))
    profile = make_profile(runtime="local", cwd="${task.repo}")

    with patch(
        "delegata.engines.local.asyncio.create_subprocess_exec",
        new_callable=AsyncMock,
        return_value=proc,
    ) as mock_exec:
        result = await engine.run(task, profile, "prompt")

    assert result["status"] == "completed"
    mock_exec.assert_called_once()
    call_argv = mock_exec.call_args.args
    assert call_argv[0] == "/usr/bin/bwrap"
    assert "--die-with-parent" in call_argv
    assert "--unshare-pid" in call_argv
    assert "--unshare-ipc" in call_argv
    assert "--unshare-net" in call_argv
    assert "--" in call_argv
    assert mock_exec.call_args.kwargs.get("start_new_session") is True
    env = mock_exec.call_args.kwargs["env"]
    assert env is not None
    assert "OPENAI_API_KEY" not in env
    assert env["HOME"] == env["TMPDIR"]


# --- doctor -------------------------------------------------------------------


def test_doctor_sandbox_mode_none(tmp_paths, monkeypatch):
    write_sandbox(tmp_paths, {"mode": "none"})
    monkeypatch.setattr(
        "delegata.cli.commands.doctor.get_available_engines",
        lambda: ["gemini"],
    )
    result = CliRunner().invoke(cli_main, ["doctor"])
    assert "sandbox.mode = none" in result.output
    assert "not required when mode is none" in result.output


def test_doctor_sandbox_mode_os_wrapper_missing(tmp_paths, monkeypatch):
    write_sandbox(tmp_paths, {"mode": "os"})
    monkeypatch.setattr(
        "delegata.cli.commands.doctor.get_available_engines",
        lambda: ["gemini"],
    )
    monkeypatch.setattr("delegata.sandbox.platform.system", lambda: "Linux")
    monkeypatch.setattr("delegata.sandbox.shutil.which", lambda _name: None)
    result = CliRunner().invoke(cli_main, ["doctor"])
    assert result.exit_code == 1
    assert "sandbox.mode = os" in result.output
    assert "bwrap" in result.output
    assert "local runners will be blocked" in result.output


def test_doctor_sandbox_mode_os_wrapper_present(tmp_paths, monkeypatch):
    write_sandbox(tmp_paths, {"mode": "os", "allow_network": False})
    monkeypatch.setattr(
        "delegata.cli.commands.doctor.get_available_engines",
        lambda: ["gemini"],
    )
    monkeypatch.setattr("delegata.sandbox.platform.system", lambda: "Linux")
    monkeypatch.setattr("delegata.sandbox.shutil.which", lambda _name: "/usr/bin/bwrap")
    result = CliRunner().invoke(cli_main, ["doctor"])
    assert "sandbox.mode = os" in result.output
    assert "bwrap at /usr/bin/bwrap" in result.output
    assert "local runners will be blocked" not in result.output


def test_os_sandbox_wrapper_info_shape():
    info = os_sandbox_wrapper_info()
    assert "platform" in info
    assert "available" in info
    assert "detail" in info
    assert isinstance(info["available"], bool)


# --- process-group reaping on timeout / cancel --------------------------------


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


@pytest.mark.asyncio
async def test_timeout_kills_child_process_group(tmp_paths, tmp_path, monkeypatch):
    """Timeout must kill nested children, not leave them as orphans."""
    write_sandbox(
        tmp_paths,
        {
            "mode": "none",
            "allowed_runners": ["spawn-sleep.sh"],
            "denied_patterns": ["rm -rf"],
            "max_runtime_seconds": 1,
        },
    )
    pid_file = tmp_path / "child.pid"
    runner = write_runner(
        tmp_path,
        "spawn-sleep.sh",
        f"#!/bin/bash\nsleep 60 &\necho $! > {pid_file}\nwait\n",
    )
    monkeypatch.setenv("DELEGATA_LOCAL_RUNNER", runner)

    repo = tmp_path / "repo"
    repo.mkdir()
    engine = LocalAgentEngine(timeout=0.3)
    task = make_task(task_id="t-timeout-pg", task_type="code", repo=str(repo))
    profile = make_profile(runtime="local", cwd="${task.repo}")

    result = await engine.run(task, profile, "prompt")
    assert result["status"] == "error"
    assert result["error"] is not None
    assert "max_runtime_seconds" in result["error"]

    # Wait briefly for the pid file (written before sleep) and confirm death.
    for _ in range(50):
        if pid_file.exists() and pid_file.read_text().strip().isdigit():
            break
        await asyncio.sleep(0.05)
    assert pid_file.exists(), "runner should have recorded the child pid"
    child_pid = int(pid_file.read_text().strip())
    for _ in range(50):
        if not _pid_alive(child_pid):
            break
        await asyncio.sleep(0.05)
    assert not _pid_alive(child_pid), f"orphan child pid {child_pid} still alive"


@pytest.mark.asyncio
async def test_cancel_kills_child_process_group(tmp_paths, tmp_path, monkeypatch):
    """CancelledError must also tear down the whole process group."""
    write_sandbox(
        tmp_paths,
        {
            "mode": "none",
            "allowed_runners": ["spawn-sleep.sh"],
            "denied_patterns": ["rm -rf"],
        },
    )
    pid_file = tmp_path / "child.pid"
    runner = write_runner(
        tmp_path,
        "spawn-sleep.sh",
        f"#!/bin/bash\nsleep 60 &\necho $! > {pid_file}\nwait\n",
    )
    monkeypatch.setenv("DELEGATA_LOCAL_RUNNER", runner)

    repo = tmp_path / "repo"
    repo.mkdir()
    engine = LocalAgentEngine(timeout=30)
    task = make_task(task_id="t-cancel-pg", task_type="code", repo=str(repo))
    profile = make_profile(runtime="local", cwd="${task.repo}")

    run_task = asyncio.create_task(engine.run(task, profile, "prompt"))
    for _ in range(100):
        if pid_file.exists() and pid_file.read_text().strip().isdigit():
            break
        await asyncio.sleep(0.05)
    assert pid_file.exists(), "runner should have recorded the child pid"
    child_pid = int(pid_file.read_text().strip())

    run_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await run_task

    for _ in range(50):
        if not _pid_alive(child_pid):
            break
        await asyncio.sleep(0.05)
    assert not _pid_alive(child_pid), f"orphan child pid {child_pid} still alive"


# --- optional live bwrap confinement ------------------------------------------


@pytest.mark.skipif(
    platform.system() != "Linux" or not shutil.which("bwrap"),
    reason="bwrap not installed",
)
@pytest.mark.skipif(
    not bwrap_probe_usable(),
    reason="bwrap cannot use unprivileged user namespaces in this environment",
)
def test_bwrap_blocks_writes_outside_repo_and_temp(tmp_path):
    repo = tmp_path / "repo"
    temp = tmp_path / "temp"
    outside = tmp_path / "outside"
    repo.mkdir()
    temp.mkdir()
    outside.mkdir()

    inside_target = repo / "ok.txt"
    outside_target = outside / "pwn.txt"

    # Write inside repo should succeed.
    ok = subprocess.run(
        build_bwrap_command(
            ["bash", "-c", f"echo hi > {inside_target}"],
            repo_dir=repo,
            temp_dir=temp,
            allow_network=False,
        ),
        capture_output=True,
        text=True,
        check=False,
    )
    assert ok.returncode == 0, ok.stderr
    assert inside_target.read_text() == "hi\n"

    # Write outside repo+temp should fail under the RO root.
    bad = subprocess.run(
        build_bwrap_command(
            ["bash", "-c", f"echo pwn > {outside_target}"],
            repo_dir=repo,
            temp_dir=temp,
            allow_network=False,
        ),
        capture_output=True,
        text=True,
        check=False,
    )
    assert bad.returncode != 0
    assert not outside_target.exists()
