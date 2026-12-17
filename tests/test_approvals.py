"""Approval / rejection audit trail (#23)."""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from pathlib import Path

from click.testing import CliRunner
from delegata.approvals import (
    ApprovalDecision,
    audit_path,
    briefing_lines,
    list_decisions,
    record_decision,
    task_fingerprint,
)
from delegata.cli.main import main as cli_main
from delegata.markdown import write_task_file
from delegata.paths import PATHS
from delegata.tasks import (
    approve_task,
    create_task_from_text,
    find_task_by_id,
    reject_task,
)
from delegata.telegram.config import write_settings_file
from delegata.telegram.redact import task_is_confidential
from delegata.telegram.service import handle_text
from tests.conftest import make_task, require


def _write_work_task(**kwargs):
    task = make_task(**kwargs)
    path = PATHS.work / f"{task.frontmatter.id}.md"
    PATHS.work.mkdir(parents=True, exist_ok=True)
    write_task_file(path, task.frontmatter, task.body)
    return require(find_task_by_id(task.frontmatter.id))


def _settings(allow: list[int], **extra: object) -> None:
    payload: dict[str, object] = {
        "allowlist": allow,
        "timezone": "UTC",
        "briefing_time": "08:00",
        "quiet_start": "23:00",
        "quiet_end": "07:00",
        "confidential_projects": [],
    }
    payload.update(extra)
    write_settings_file(payload)


def _read_raw_lines() -> list[str]:
    path = audit_path()
    assert path.is_file()
    return [
        line for line in path.read_text(encoding="utf-8").splitlines() if line.strip()
    ]


def test_cli_approve_records_actor_channel_fingerprint_and_tz(tmp_paths, monkeypatch):
    monkeypatch.setattr("delegata.approvals.getpass.getuser", lambda: "audit-user")
    task = _write_work_task(
        task_id="task-approve-cli",
        approval="required",
        task_type="ops",
        title="Deploy canary",
        body="deploy to production",
    )
    expected_fp = task_fingerprint(task)

    result = CliRunner().invoke(cli_main, ["approve", "task-approve-cli"])
    assert result.exit_code == 0, result.output

    entries = list_decisions()
    assert len(entries) == 1
    entry = entries[0]
    assert entry.decision == "approved"
    assert entry.actor == "audit-user"
    assert entry.channel == "cli"
    assert entry.task_id == "task-approve-cli"
    assert entry.task_fingerprint == expected_fp
    parsed = datetime.fromisoformat(entry.timestamp)
    assert parsed.tzinfo is not None
    assert parsed.utcoffset() == datetime.now(tz=UTC).utcoffset()


def test_cli_reject_records_decision_and_scrubbed_reason(tmp_paths, monkeypatch):
    monkeypatch.setattr("delegata.approvals.getpass.getuser", lambda: "rejector")
    _write_work_task(
        task_id="task-reject-cli",
        approval="auto",
        task_type="knowledge",
        title="Summarise notes",
        body="research caching",
    )

    result = CliRunner().invoke(
        cli_main,
        ["task", "reject", "task-reject-cli", "--reason", "needs more detail"],
    )
    assert result.exit_code == 0, result.output

    entries = list_decisions()
    assert len(entries) == 1
    entry = entries[0]
    assert entry.decision == "rejected"
    assert entry.actor == "rejector"
    assert entry.channel == "cli"
    assert entry.task_id == "task-reject-cli"
    assert entry.reason == "needs more detail"
    assert entry.task_fingerprint


def test_telegram_approve_and_reject_record_user_and_channel(tmp_paths):
    _settings([99])
    # Knowledge task without external-action keywords: single-tap approve.
    task = create_task_from_text(
        "Summarise the quarterly research notes carefully",
        task_type="knowledge",
    )
    task.frontmatter.approval = "required"
    write_task_file(task.path, task.frontmatter, task.body)
    task = require(find_task_by_id(task.frontmatter.id))
    expected_fp = task_fingerprint(task)

    approved = handle_text(
        user_id=99,
        chat_id=99,
        text=f"/approve {task.frontmatter.id}",
        now=datetime(2026, 6, 1, 12, 0, tzinfo=UTC),
    )
    assert any("Approved" in reply.text for reply in approved)

    entries = list_decisions()
    assert len(entries) == 1
    entry = entries[0]
    assert entry.decision == "approved"
    assert entry.actor == "telegram:99"
    assert entry.channel == "telegram"
    assert entry.task_id == task.frontmatter.id
    assert entry.task_fingerprint == expected_fp

    rejected = handle_text(
        user_id=99,
        chat_id=99,
        text=f"/reject {task.frontmatter.id} hold off",
        now=datetime(2026, 6, 1, 12, 5, tzinfo=UTC),
    )
    assert any(
        "Rejected" in reply.text or "blocked" in reply.text.lower()
        for reply in rejected
    )

    entries = list_decisions()
    assert len(entries) == 2
    latest = entries[0]
    assert latest.decision == "rejected"
    assert latest.actor == "telegram:99"
    assert latest.channel == "telegram"
    assert latest.task_id == task.frontmatter.id
    assert latest.reason == "hold off"


def test_append_only_preserves_prior_entries(tmp_paths, monkeypatch):
    monkeypatch.setattr("delegata.approvals.getpass.getuser", lambda: "alice")
    first = _write_work_task(
        task_id="task-a1",
        approval="required",
        title="First",
        body="body one",
    )
    require(approve_task(first.frontmatter.id, actor="alice", channel="cli"))
    second = _write_work_task(
        task_id="task-a2",
        approval="required",
        title="Second",
        body="body two",
    )
    require(reject_task(second.frontmatter.id, "nope", actor="alice", channel="cli"))

    lines = _read_raw_lines()
    assert len(lines) == 2
    parsed = [json.loads(line) for line in lines]
    assert parsed[0]["task_id"] == "task-a1"
    assert parsed[0]["decision"] == "approved"
    assert parsed[1]["task_id"] == "task-a2"
    assert parsed[1]["decision"] == "rejected"
    # Second write must not truncate the file.
    assert audit_path().stat().st_size >= sum(len(line) + 1 for line in lines)


def test_confidentiality_omits_bodies_secrets_and_reasons(tmp_paths):
    _settings([1], confidential_projects=["client-alpha"])
    task = create_task_from_text(
        "Review Acme Corp secret clause with token sk-abcdefghijklmnopqrstuvwxyz012345",
        project="client-alpha",
        task_type="knowledge",
    )
    task.frontmatter.approval = "required"
    secret_body = (
        "Acme Corp confidential body with password=hunter2 and "
        "Authorization: Bearer abcdefghijklmnop"
    )
    write_task_file(task.path, task.frontmatter, secret_body)
    task = require(find_task_by_id(task.frontmatter.id))
    assert task_is_confidential(task)

    require(
        reject_task(
            task.frontmatter.id,
            "leaks password=hunter2 and sk-abcdefghijklmnopqrstuvwxyz012345",
            actor="telegram:1",
            channel="telegram",
        )
    )

    raw = audit_path().read_text(encoding="utf-8")
    assert "Acme" not in raw
    assert "hunter2" not in raw
    assert "sk-abcdefghijklmnopqrstuvwxyz012345" not in raw
    assert secret_body not in raw
    assert "password=" not in raw

    entry = list_decisions()[0]
    assert entry.task_id == task.frontmatter.id
    assert entry.reason is None
    assert "body" not in entry.to_dict()
    assert entry.decision == "rejected"


def test_audit_file_created_with_restrictive_permissions(tmp_paths):
    task = _write_work_task(task_id="task-perm", approval="required", body="x")
    require(approve_task(task.frontmatter.id, actor="bob", channel="cli"))
    mode = audit_path().stat().st_mode & 0o777
    assert mode == 0o600


def test_list_decisions_skips_malformed_and_empty_lines(tmp_paths):
    path = audit_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    good = ApprovalDecision(
        decision="approved",
        actor="carol",
        timestamp="2026-06-01T12:00:00+00:00",
        channel="cli",
        task_id="task-ok",
        task_fingerprint="abc123",
    )
    with path.open("a", encoding="utf-8") as handle:
        handle.write("\n")
        handle.write("not-json\n")
        handle.write("{]\n")
        handle.write(json.dumps({"decision": "approved"}) + "\n")  # incomplete
        handle.write(json.dumps(good.to_dict()) + "\n")
    os.chmod(path, 0o600)

    entries = list_decisions()
    assert len(entries) == 1
    assert entries[0].task_id == "task-ok"


def test_cli_audit_text_and_json(tmp_paths, monkeypatch):
    monkeypatch.setattr("delegata.approvals.getpass.getuser", lambda: "dave")
    task = _write_work_task(task_id="task-audit-cli", approval="required", body="ok")
    require(approve_task(task.frontmatter.id, actor="dave", channel="cli"))

    text = CliRunner().invoke(cli_main, ["audit", "--limit", "5"])
    assert text.exit_code == 0, text.output
    assert "task-audit-cli" in text.output
    assert "approved" in text.output
    assert "cli/dave" in text.output

    as_json = CliRunner().invoke(
        cli_main, ["audit", "--json", "--task-id", "task-audit-cli"]
    )
    assert as_json.exit_code == 0, as_json.output
    payload = json.loads(as_json.output)
    assert isinstance(payload, list)
    assert len(payload) == 1
    assert payload[0]["decision"] == "approved"
    assert payload[0]["task_id"] == "task-audit-cli"
    assert "task_fingerprint" in payload[0]


def test_briefing_includes_recent_approvals_without_bodies(tmp_paths, monkeypatch):
    monkeypatch.setattr("delegata.approvals.getpass.getuser", lambda: "erin")
    task = _write_work_task(
        task_id="task-brief",
        approval="required",
        title="Secret title should not appear in audit summary alone",
        body="SECRET_BODY_VALUE_XYZ",
    )
    require(approve_task(task.frontmatter.id, actor="erin", channel="cli"))

    lines = briefing_lines(limit=5)
    assert lines
    joined = "\n".join(lines)
    assert "task-brief" in joined
    assert "approved" in joined
    assert "SECRET_BODY_VALUE_XYZ" not in joined

    out = CliRunner().invoke(cli_main, ["briefing"]).output
    assert "Recent approvals" in out
    assert "task-brief" in out
    assert "SECRET_BODY_VALUE_XYZ" not in out


def test_fingerprint_recorded_before_mutation(tmp_paths):
    task = _write_work_task(
        task_id="task-fp",
        approval="required",
        task_type="ops",
        title="Deploy",
        body="deploy to production",
    )
    before = task_fingerprint(task)
    require(approve_task(task.frontmatter.id, actor="frank", channel="cli"))
    reloaded = require(find_task_by_id("task-fp"))
    after = task_fingerprint(reloaded)
    assert before != after
    assert list_decisions()[0].task_fingerprint == before
    assert len(before) == 64


def test_record_decision_direct_metadata_only(tmp_paths):
    task = _write_work_task(
        task_id="task-direct",
        title="Title with sk-abcdefghijklmnopqrstuvwxyz012345",
        body="body must never be stored",
    )
    entry = record_decision(
        decision="approved",
        task=task,
        fingerprint="f" * 64,
        actor="grace",
        channel="cli",
        reason="api_key=supersecretvalue123456789012",
        moment=datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC),
    )
    assert entry.timestamp == "2026-01-02T03:04:05+00:00"
    raw = Path(audit_path()).read_text(encoding="utf-8")
    assert "body must never be stored" not in raw
    assert "supersecretvalue" not in raw
    # Scrubbed reason may remain as a redacted one-liner, never the raw secret.
    stored = list_decisions()[0]
    assert stored.reason is None or "supersecretvalue" not in stored.reason
