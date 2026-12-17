"""Telegram bot logic with Telegram and whisper mocked."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import yaml
from delegata.markdown import read_task_file, write_task_file
from delegata.paths import PATHS
from delegata.tasks import create_task_from_text, find_task_by_id
from delegata.telegram.config import (
    BotState,
    CallbackToken,
    load_settings,
    load_state,
    make_callback_token,
    save_state,
    write_settings_file,
)
from delegata.telegram.parse import parse_intent
from delegata.telegram.quiet import (
    briefing_due,
    in_quiet_hours,
    should_deliver,
)
from delegata.telegram.redact import (
    GENERIC_WITHHELD,
    redact_text,
    task_is_confidential,
)
from delegata.telegram.risk import is_high_risk
from delegata.telegram.service import (
    Outgoing,
    gate,
    handle_callback,
    handle_text,
    hold_outgoing,
    scheduled_messages,
    settle_scheduled,
)
from tests.conftest import require


def _write_registry(tmp_path: Path, projects: dict[str, Any]) -> None:
    registry = tmp_path / "projects" / "registry.yaml"
    registry.parent.mkdir(parents=True, exist_ok=True)
    registry.write_text(
        yaml.safe_dump({"projects": projects}, sort_keys=False),
        encoding="utf-8",
    )


def _settings(allow: list[int], **extra: object) -> None:
    payload: dict[str, object] = {
        "allowlist": allow,
        "timezone": "Asia/Singapore",
        "briefing_time": "08:00",
        "quiet_start": "23:00",
        "quiet_end": "07:00",
        "confidential_projects": [],
    }
    payload.update(extra)
    write_settings_file(payload)


def _token_state(
    token: str,
    task_id: str,
    *,
    chat_id: int,
    user_id: int | None = None,
    created_at: datetime | str | None = None,
) -> BotState:
    """BotState with one chat-scoped callback token (replaces legacy string map)."""
    owner = user_id if user_id is not None else chat_id
    return BotState(
        tokens={
            token: make_callback_token(
                task_id,
                chat_id=chat_id,
                user_id=owner,
                # Default to wall clock so load_state() TTL prune does not drop it.
                created_at=created_at
                if created_at is not None
                else datetime.now(tz=UTC),
            )
        },
        chats={str(owner): chat_id},
    )


def test_allowlist_rejects_stranger(tmp_paths):
    _settings([111])
    assert gate(111, 999, "private", "message") is True
    assert gate(222, 888, "private", "message") is False
    log = PATHS.logs / "telegram.log"
    assert log.is_file()
    text = log.read_text(encoding="utf-8")
    assert "ignored user_id=222" in text
    assert "hello" not in text.lower()


def test_non_private_chat_ignored(tmp_paths):
    _settings([111])
    assert gate(111, 111, "group", "message") is False


def test_task_creation_via_message(tmp_paths):
    _settings([42])
    replies = handle_text(
        user_id=42, chat_id=42, text="/new Draft the weekly status email"
    )
    assert len(replies) == 1
    assert "Queued" in replies[0].text or "Saved" in replies[0].text
    tasks = list(PATHS.work.glob("*.md"))
    assert len(tasks) == 1
    task = read_task_file(tasks[0])
    assert task.frontmatter.status == "queued"
    assert "telegram" in task.body.lower()


def test_redact_confidential_project(tmp_paths):
    _settings([1], confidential_projects=["client-alpha"])
    task = create_task_from_text(
        "Summarise Acme Corp contract for client-alpha",
        project="client-alpha",
    )
    task.body = f"{task.body}\nAcme Corp secret clause 7"
    write_task_file(task.path, task.frontmatter, task.body)
    assert task_is_confidential(task)
    outbound = handle_text(user_id=1, chat_id=1, text=f"/show {task.frontmatter.id}")
    assert len(outbound) == 1
    assert "Acme" not in outbound[0].text
    assert "Confidential" in outbound[0].text
    assert redact_text("Update for client-alpha stakeholder") == GENERIC_WITHHELD


def test_high_risk_approve_requires_double_confirm(tmp_paths):
    _settings([7])
    task = create_task_from_text("Send slack update to the team", task_type="ops")
    assert task.frontmatter.approval == "required"
    assert is_high_risk(task)

    first = handle_text(
        user_id=7,
        chat_id=7,
        text=f"/approve {task.frontmatter.id}",
        now=datetime(2026, 6, 1, 12, 0, tzinfo=UTC),
    )
    assert any("High-risk" in reply.text for reply in first)
    unchanged = find_task_by_id(task.frontmatter.id)
    assert unchanged is not None
    assert unchanged.frontmatter.approval == "required"

    second = handle_text(
        user_id=7,
        chat_id=7,
        text=f"/approve {task.frontmatter.id} confirm",
        now=datetime(2026, 6, 1, 12, 1, tzinfo=UTC),
    )
    assert any(
        "Approved" in reply.text or "confidential" in reply.text.lower()
        for reply in second
    )
    updated = find_task_by_id(task.frontmatter.id)
    assert updated is not None
    assert updated.frontmatter.approval == "auto"


def test_callback_confirm_double_tap(tmp_paths):
    _settings([3])
    task = create_task_from_text("deploy to production now", task_type="ops")
    token = "deadbeef"
    save_state(_token_state(token, task.frontmatter.id, chat_id=3, user_id=3))

    first = handle_callback(
        user_id=3,
        chat_id=3,
        data=f"a:{token}",
        now=datetime(2026, 6, 1, 12, 0, tzinfo=UTC),
    )
    assert any("Confirm" in reply.text or "High-risk" in reply.text for reply in first)
    assert (
        require(find_task_by_id(task.frontmatter.id)).frontmatter.approval == "required"
    )

    confirm = handle_callback(
        user_id=3,
        chat_id=3,
        data=f"c:{token}",
        now=datetime(2026, 6, 1, 12, 0, 30, tzinfo=UTC),
    )
    assert confirm
    assert require(find_task_by_id(task.frontmatter.id)).frontmatter.approval == "auto"


def test_quiet_hours_hold_and_briefing(tmp_paths):
    _settings([5])
    # 23:30 SGT = 15:30 UTC
    moment = datetime(2026, 6, 1, 15, 30, tzinfo=UTC)
    settings = load_settings()
    assert in_quiet_hours(moment, settings)
    assert should_deliver(False, moment, settings) is False
    held = Outgoing("Non-urgent reminder", urgent=False)
    assert hold_outgoing(5, held, now=moment)
    state = load_state()
    assert state.held

    morning = datetime(2026, 6, 2, 0, 30, tzinfo=UTC)  # 08:30 SGT
    assert briefing_due(morning, settings, None)
    with patch("delegata.telegram.service.briefing_text", return_value="Briefing body"):
        outgoing = scheduled_messages(now=morning)
    assert outgoing
    # Reading schedules nothing as sent: that is settled after the send.
    state = load_state()
    assert state.last_briefing_date is None
    assert len(state.held) == 1
    settle_scheduled([(item, True) for item in outgoing], now=morning)
    state = load_state()
    assert state.last_briefing_date == "2026-06-02"
    assert state.held == []


def test_parse_plain_language_new():
    intent = parse_intent("remind me to file the expense report")
    assert intent.kind == "new"
    assert "expense" in intent.text


def test_setup_stores_token_in_home_env(isolated_home, monkeypatch):
    monkeypatch.chdir(isolated_home)
    from delegata.cli.commands.telegram import apply_setup

    summary = apply_setup(token="123456:TESTTOKEN", allow=(99,))
    assert "99" in summary
    env_path = isolated_home / ".env"
    assert env_path.is_file()
    assert "TELEGRAM_BOT_TOKEN=123456:TESTTOKEN" in env_path.read_text(encoding="utf-8")


@pytest.mark.asyncio
async def test_voice_transcription_mocked(tmp_paths, monkeypatch):
    _settings([2])
    with patch(
        "delegata.telegram.bot.transcribe_file",
        return_value="new task buy milk",
    ):
        from delegata.telegram.bot import on_message

        message = MagicMock()
        message.voice = MagicMock(duration=3)
        message.audio = None
        message.text = None
        message.reply_text = AsyncMock()

        user = MagicMock()
        user.id = 2
        chat = MagicMock()
        chat.id = 2
        chat.type = "private"

        update = MagicMock()
        update.message = message
        update.effective_user = user
        update.effective_chat = chat

        async def fake_download(*_args, **_kwargs):
            return None

        telegram_file = MagicMock()
        telegram_file.download_to_drive = fake_download
        message.voice.get_file = AsyncMock(return_value=telegram_file)

        with patch("delegata.telegram.bot._send_replies", new=AsyncMock()) as send:
            await on_message(update, None)
        send.assert_called_once()


def test_cross_path_text_then_button_confirm(tmp_paths):
    _settings([11])
    task = create_task_from_text("Send email to stakeholders", task_type="ops")
    now = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
    first = handle_text(
        user_id=11,
        chat_id=11,
        text=f"/approve {task.frontmatter.id}",
        now=now,
    )
    assert any("High-risk" in reply.text for reply in first)
    token = None
    for reply in first:
        for row in reply.buttons:
            for button in row:
                if button.text == "Confirm":
                    token = button.callback_data.split(":", 1)[1]
    assert token
    assert (
        require(find_task_by_id(task.frontmatter.id)).frontmatter.approval == "required"
    )

    confirm = handle_callback(
        user_id=11,
        chat_id=11,
        data=f"c:{token}",
        now=datetime(2026, 6, 1, 12, 1, tzinfo=UTC),
    )
    assert any("Approved" in reply.text for reply in confirm)
    assert require(find_task_by_id(task.frontmatter.id)).frontmatter.approval == "auto"


def test_cross_path_button_then_text_confirm(tmp_paths):
    _settings([12])
    task = create_task_from_text("deploy to production tonight", task_type="ops")
    token = "aabbccdd"
    save_state(_token_state(token, task.frontmatter.id, chat_id=12, user_id=12))
    first = handle_callback(
        user_id=12,
        chat_id=12,
        data=f"a:{token}",
        now=datetime(2026, 6, 1, 12, 0, tzinfo=UTC),
    )
    assert any("High-risk" in reply.text for reply in first)
    assert (
        require(find_task_by_id(task.frontmatter.id)).frontmatter.approval == "required"
    )

    second = handle_text(
        user_id=12,
        chat_id=12,
        text=f"/approve {task.frontmatter.id} confirm",
        now=datetime(2026, 6, 1, 12, 1, tzinfo=UTC),
    )
    assert any("Approved" in reply.text for reply in second)
    assert require(find_task_by_id(task.frontmatter.id)).frontmatter.approval == "auto"


def test_cancel_clears_pending_approval(tmp_paths):
    _settings([13])
    task = create_task_from_text("delete production database", task_type="ops")
    token = "eeff0011"
    save_state(_token_state(token, task.frontmatter.id, chat_id=13, user_id=13))
    handle_callback(
        user_id=13,
        chat_id=13,
        data=f"a:{token}",
        now=datetime(2026, 6, 1, 12, 0, tzinfo=UTC),
    )
    assert task.frontmatter.id in load_state().pending

    cancelled = handle_callback(
        user_id=13,
        chat_id=13,
        data=f"x:{token}",
        now=datetime(2026, 6, 1, 12, 1, tzinfo=UTC),
    )
    assert any("cancelled" in reply.text.lower() for reply in cancelled)
    assert task.frontmatter.id not in load_state().pending
    assert (
        require(find_task_by_id(task.frontmatter.id)).frontmatter.approval == "required"
    )

    orphan = handle_callback(
        user_id=13,
        chat_id=13,
        data=f"c:{token}",
        now=datetime(2026, 6, 1, 12, 2, tzinfo=UTC),
    )
    assert any("Nothing to confirm" in reply.text for reply in orphan)
    assert (
        require(find_task_by_id(task.frontmatter.id)).frontmatter.approval == "required"
    )


def test_high_risk_confirm_expires(tmp_paths):
    from datetime import timedelta

    from delegata.telegram.config import CONFIRM_TTL

    _settings([14])
    task = create_task_from_text("force push to main", task_type="ops")
    start = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
    handle_text(
        user_id=14,
        chat_id=14,
        text=f"/approve {task.frontmatter.id}",
        now=start,
    )
    assert task.frontmatter.id in load_state().pending

    late = start + CONFIRM_TTL + timedelta(seconds=1)
    expired = handle_text(
        user_id=14,
        chat_id=14,
        text=f"/approve {task.frontmatter.id} confirm",
        now=late,
    )
    assert any("Nothing to confirm" in reply.text for reply in expired)
    assert (
        require(find_task_by_id(task.frontmatter.id)).frontmatter.approval == "required"
    )


def test_held_message_keeps_buttons_after_quiet_hours(tmp_paths):
    from delegata.telegram.service import Button

    _settings([15])
    moment = datetime(2026, 6, 1, 15, 30, tzinfo=UTC)  # 23:30 SGT
    held = Outgoing(
        "Review this ops task",
        buttons=[[Button("Approve", "a:abcd1234"), Button("Reject", "r:abcd1234")]],
        urgent=False,
    )
    assert hold_outgoing(15, held, now=moment)
    morning = datetime(2026, 6, 2, 0, 30, tzinfo=UTC)  # 08:30 SGT
    with patch(
        "delegata.telegram.service.briefing_due",
        return_value=False,
    ):
        outgoing = scheduled_messages(now=morning)
    assert len(outgoing) == 1
    assert outgoing[0].text == "Review this ops task"
    assert outgoing[0].buttons == [
        [
            {"text": "Approve", "callback_data": "a:abcd1234"},
            {"text": "Reject", "callback_data": "r:abcd1234"},
        ]
    ]


def test_ffmpeg_timeout_raises_transcribe_error(tmp_paths, monkeypatch):
    import subprocess

    from delegata.telegram.transcribe import TranscribeError, transcribe_file

    _settings([16])
    audio = tmp_paths / "note.ogg"
    audio.write_bytes(b"not-really-audio")
    binary = tmp_paths / "whisper-cli"
    binary.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    binary.chmod(0o755)
    model = tmp_paths / "ggml-base.en.bin"
    model.write_bytes(b"model")
    write_settings_file(
        {
            "allowlist": [16],
            "whisper_bin": str(binary),
            "whisper_model": str(model),
        }
    )

    def fake_run(cmd, **_kwargs):
        head = Path(str(cmd[0])).name if cmd else ""
        if head == "ffmpeg":
            raise subprocess.TimeoutExpired(cmd=cmd, timeout=180)
        return MagicMock(returncode=1, stdout="", stderr="")

    monkeypatch.setattr(
        "delegata.telegram.transcribe.shutil.which",
        lambda name: "/usr/bin/ffmpeg" if name == "ffmpeg" else None,
    )
    monkeypatch.setattr("delegata.telegram.transcribe.subprocess.run", fake_run)
    with pytest.raises(TranscribeError, match="ffmpeg failed"):
        transcribe_file(audio)


def test_malformed_state_file_loads(tmp_paths):
    from delegata.telegram.config import state_path

    path = state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        """
{
  "tokens": {"good": "task-1", "bad": {"nested": true}},
  "pending": {
    "task-1": {"action": "approve", "until": "2099-01-01T00:00:00+00:00"},
    "broken": "not-a-dict"
  },
  "chats": {"1": 99, "2": "nope", "3": null},
  "held": [{"chat_id": "oops"}, {"chat_id": 5, "text": "ok", "buttons": []}],
  "last_briefing_date": null
}
""",
        encoding="utf-8",
    )
    state = load_state()
    # Legacy string-only tokens and fingerprint-less pending are pruned in memory.
    assert state.tokens == {}
    assert "task-1" not in state.pending
    assert "broken" not in state.pending
    assert state.chats == {"1": 99}
    assert len(state.held) == 1
    assert state.held[0].chat_id == 5


def test_redact_via_registry_alias(tmp_paths):
    _settings([21])
    repo = tmp_paths / "secret-repo"
    repo.mkdir()
    _write_registry(
        tmp_paths,
        {
            "secret-client": {
                "repo": str(repo),
                "confidential": True,
                "aliases": ["sc-alias"],
            }
        },
    )
    task = create_task_from_text(
        "Prepare confidential deal memo for stakeholders",
        project="sc-alias",
    )
    assert task_is_confidential(task)
    outbound = handle_text(user_id=21, chat_id=21, text=f"/show {task.frontmatter.id}")
    assert len(outbound) == 1
    assert "deal memo" not in outbound[0].text.lower()
    assert "Confidential" in outbound[0].text
    assert redact_text("Ping sc-alias about timeline") == GENERIC_WITHHELD


def test_visibility_confidential_hides_title_in_cards_and_lists(tmp_paths):
    _settings([22])
    repo = tmp_paths / "vis-repo"
    repo.mkdir()
    _write_registry(
        tmp_paths,
        {
            "quiet-org": {
                "repo": str(repo),
                "visibility": "confidential",
            }
        },
    )
    secret_title = "QuietOrg merger board pack"
    task = create_task_from_text(secret_title, project="quiet-org")
    assert task_is_confidential(task)

    show = handle_text(user_id=22, chat_id=22, text=f"/show {task.frontmatter.id}")
    assert len(show) == 1
    assert secret_title not in show[0].text
    assert task.frontmatter.id not in show[0].text
    assert "Confidential" in show[0].text

    listed = handle_text(user_id=22, chat_id=22, text="/tasks")
    joined = "\n".join(message.text for message in listed)
    assert secret_title not in joined
    assert task.frontmatter.id not in joined


def test_briefing_hides_confidential_titles_and_ids(tmp_paths):
    from delegata.telegram.service import briefing_text

    _settings([23], confidential_projects=["brief-secret"])
    task = create_task_from_text(
        "BriefSecret board strategy memo",
        project="brief-secret",
        task_type="ops",
    )
    assert task_is_confidential(task)
    assert task.frontmatter.approval == "required"

    raw = briefing_text()
    assert task.frontmatter.id not in raw
    assert "BriefSecret" not in raw
    assert "board strategy" not in raw.lower()
    assert "Confidential task" in raw

    replies = handle_text(user_id=23, chat_id=23, text="/briefing")
    assert len(replies) == 1
    assert task.frontmatter.id not in replies[0].text
    assert "BriefSecret" not in replies[0].text


def test_stale_pending_cannot_approve_after_task_changes(tmp_paths):
    from delegata.tasks import approve_task, reject_task

    _settings([24])
    now = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
    later = datetime(2026, 6, 1, 12, 1, tzinfo=UTC)

    rejected = create_task_from_text("email the whole company", task_type="ops")
    token = "aabb0011"
    save_state(_token_state(token, rejected.frontmatter.id, chat_id=24, user_id=24))
    handle_callback(
        user_id=24,
        chat_id=24,
        data=f"a:{token}",
        now=now,
    )
    reject_task(rejected.frontmatter.id, "cancelled offline")
    snap = find_task_by_id(rejected.frontmatter.id)
    assert snap is not None
    assert snap.frontmatter.status == "blocked"
    assert snap.frontmatter.approval == "required"

    button_confirm = handle_callback(
        user_id=24,
        chat_id=24,
        data=f"c:{token}",
        now=later,
    )
    after_reject = find_task_by_id(rejected.frontmatter.id)
    assert after_reject is not None
    assert after_reject.frontmatter.status == snap.frontmatter.status
    assert after_reject.frontmatter.approval == snap.frontmatter.approval
    assert any("unchanged" in reply.text.lower() for reply in button_confirm)

    approved = create_task_from_text("deploy to production tomorrow", task_type="ops")
    handle_text(
        user_id=24,
        chat_id=24,
        text=f"/approve {approved.frontmatter.id}",
        now=now,
    )
    approve_task(approved.frontmatter.id)
    snap_approved = find_task_by_id(approved.frontmatter.id)
    assert snap_approved is not None
    assert snap_approved.frontmatter.approval == "auto"

    typed_confirm = handle_text(
        user_id=24,
        chat_id=24,
        text=f"/approve {approved.frontmatter.id} confirm",
        now=later,
    )
    after_approve = find_task_by_id(approved.frontmatter.id)
    assert after_approve is not None
    assert after_approve.frontmatter.approval == "auto"
    assert after_approve.frontmatter.status == snap_approved.frontmatter.status
    assert any(
        "unchanged" in reply.text.lower() or "already allows" in reply.text.lower()
        for reply in typed_confirm
    )


def test_approve_reject_retry_requires_fresh_approval(tmp_paths):
    """Live #13 finding: Approve → Reject → Retry must not leave approval: auto."""
    from delegata.daemon import runnable_queued_tasks
    from delegata.policy import needs_approval_before_run

    _settings([30])
    now = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
    later = datetime(2026, 6, 1, 12, 1, tzinfo=UTC)

    task = create_task_from_text("deploy to production now", task_type="ops")
    assert task.frontmatter.approval == "required"
    token = "f0e1d2c3"
    save_state(_token_state(token, task.frontmatter.id, chat_id=30, user_id=30))

    handle_callback(
        user_id=30,
        chat_id=30,
        data=f"a:{token}",
        now=now,
    )
    handle_callback(
        user_id=30,
        chat_id=30,
        data=f"c:{token}",
        now=later,
    )
    assert require(find_task_by_id(task.frontmatter.id)).frontmatter.approval == "auto"

    reject_replies = handle_callback(
        user_id=30,
        chat_id=30,
        data=f"r:{token}",
        now=later,
    )
    assert reject_replies
    blocked = require(find_task_by_id(task.frontmatter.id))
    assert blocked.frontmatter.status == "blocked"
    assert blocked.frontmatter.approval == "required"

    retry_replies = handle_text(
        user_id=30,
        chat_id=30,
        text=f"/retry {task.frontmatter.id}",
        now=later,
    )
    assert any("Queued again" in reply.text for reply in retry_replies)
    requeued = require(find_task_by_id(task.frontmatter.id))
    assert requeued.frontmatter.status == "queued"
    assert requeued.frontmatter.approval == "required"
    assert needs_approval_before_run(requeued.frontmatter)
    assert runnable_queued_tasks(limit=10) == []
    assert any("approval: required" in reply.text for reply in retry_replies)


def test_reject_and_retry_clear_pending_before_confirm(tmp_paths):
    from delegata.tasks import reject_task

    _settings([31])
    now = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
    later = datetime(2026, 6, 1, 12, 1, tzinfo=UTC)

    rejected = create_task_from_text("send email to the list", task_type="ops")
    handle_text(
        user_id=31,
        chat_id=31,
        text=f"/approve {rejected.frontmatter.id}",
        now=now,
    )
    assert rejected.frontmatter.id in load_state().pending

    handle_text(
        user_id=31,
        chat_id=31,
        text=f"/reject {rejected.frontmatter.id} not now",
        now=later,
    )
    assert rejected.frontmatter.id not in load_state().pending

    handle_text(
        user_id=31,
        chat_id=31,
        text=f"/retry {rejected.frontmatter.id}",
        now=later,
    )
    assert (
        require(find_task_by_id(rejected.frontmatter.id)).frontmatter.status == "queued"
    )
    confirm = handle_text(
        user_id=31,
        chat_id=31,
        text=f"/approve {rejected.frontmatter.id} confirm",
        now=later,
    )
    assert (
        require(find_task_by_id(rejected.frontmatter.id)).frontmatter.approval
        == "required"
    )
    assert any("Nothing to confirm" in reply.text for reply in confirm)

    # CLI reject leaves telegram pending; Retry must clear it.
    leftover = create_task_from_text("deploy to production now", task_type="ops")
    handle_text(
        user_id=31,
        chat_id=31,
        text=f"/approve {leftover.frontmatter.id}",
        now=now,
    )
    assert leftover.frontmatter.id in load_state().pending
    reject_task(leftover.frontmatter.id, "cli reject")
    handle_text(
        user_id=31,
        chat_id=31,
        text=f"/retry {leftover.frontmatter.id}",
        now=later,
    )
    assert leftover.frontmatter.id not in load_state().pending
    confirm_retry = handle_text(
        user_id=31,
        chat_id=31,
        text=f"/approve {leftover.frontmatter.id} confirm",
        now=later,
    )
    assert (
        require(find_task_by_id(leftover.frontmatter.id)).frontmatter.approval
        == "required"
    )
    assert any("Nothing to confirm" in reply.text for reply in confirm_retry)


def test_fingerprint_mismatch_refuses_confirm_after_body_edit(tmp_paths):
    _settings([32])
    now = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
    later = datetime(2026, 6, 1, 12, 1, tzinfo=UTC)
    task = create_task_from_text("send slack update tonight", task_type="ops")
    handle_text(
        user_id=32,
        chat_id=32,
        text=f"/approve {task.frontmatter.id}",
        now=now,
    )
    assert task.frontmatter.id in load_state().pending

    edited = find_task_by_id(task.frontmatter.id)
    assert edited is not None
    edited.body = edited.body + "\n\nEdited offline while pending."
    write_task_file(edited.path, edited.frontmatter, edited.body)

    confirm = handle_text(
        user_id=32,
        chat_id=32,
        text=f"/approve {task.frontmatter.id} confirm",
        now=later,
    )
    after = find_task_by_id(task.frontmatter.id)
    assert after is not None
    assert after.frontmatter.approval == "required"
    assert task.frontmatter.id not in load_state().pending
    assert any("task changed" in reply.text.lower() for reply in confirm)


def test_repeated_approve_keeps_original_deadline(tmp_paths):
    _settings([33])
    start = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
    task = create_task_from_text("purchase new licenses", task_type="ops")
    handle_text(
        user_id=33,
        chat_id=33,
        text=f"/approve {task.frontmatter.id}",
        now=start,
    )
    first_until = load_state().pending[task.frontmatter.id].until

    handle_text(
        user_id=33,
        chat_id=33,
        text=f"/approve {task.frontmatter.id}",
        now=datetime(2026, 6, 1, 12, 5, tzinfo=UTC),
    )
    second = load_state().pending[task.frontmatter.id]
    assert second.until == first_until
    assert (
        "High-risk"
        in handle_text(
            user_id=33,
            chat_id=33,
            text=f"/approve {task.frontmatter.id}",
            now=datetime(2026, 6, 1, 12, 6, tzinfo=UTC),
        )[0].text
    )


def test_cancel_without_pending_is_noop(tmp_paths):
    _settings([34])
    task = create_task_from_text("delete production backups", task_type="ops")
    token = "ccddeeff"
    save_state(_token_state(token, task.frontmatter.id, chat_id=34, user_id=34))
    replies = handle_callback(
        user_id=34,
        chat_id=34,
        data=f"x:{token}",
        now=datetime(2026, 6, 1, 12, 0, tzinfo=UTC),
    )
    assert any("Nothing to cancel" in reply.text for reply in replies)
    assert (
        require(find_task_by_id(task.frontmatter.id)).frontmatter.approval == "required"
    )


def test_expired_pending_pruned_and_confirm_clears(tmp_paths):
    from datetime import timedelta

    from delegata.telegram.config import (
        CONFIRM_TTL,
        PendingConfirm,
        prune_expired_pending,
    )

    _settings([35])
    start = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
    task = create_task_from_text("force push the release", task_type="ops")
    handle_text(
        user_id=35,
        chat_id=35,
        text=f"/approve {task.frontmatter.id}",
        now=start,
    )
    assert task.frontmatter.id in load_state().pending

    late = start + CONFIRM_TTL + timedelta(seconds=5)
    handle_text(user_id=35, chat_id=35, text="/help", now=late)
    assert task.frontmatter.id not in load_state().pending

    # Expired leftover still on disk is pruned by prune_expired_pending.
    stale = BotState(
        pending={
            task.frontmatter.id: PendingConfirm(
                action="approve",
                until=(start + CONFIRM_TTL).isoformat(),
                fingerprint="deadbeef",
            )
        }
    )
    assert prune_expired_pending(stale, late) is True
    assert task.frontmatter.id not in stale.pending

    confirm = handle_text(
        user_id=35,
        chat_id=35,
        text=f"/approve {task.frontmatter.id} confirm",
        now=late,
    )
    assert (
        require(find_task_by_id(task.frontmatter.id)).frontmatter.approval == "required"
    )
    assert any("Nothing to confirm" in reply.text for reply in confirm)


def test_legacy_pending_without_fingerprint_refused(tmp_paths):
    from delegata.telegram.config import state_path

    _settings([36])
    task = create_task_from_text("send billing email", task_type="ops")
    path = state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "{\n"
        '  "tokens": {},\n'
        '  "pending": {\n'
        f'    "{task.frontmatter.id}": '
        '{"action": "approve", "until": "2099-01-01T00:00:00+00:00"}\n'
        "  },\n"
        '  "chats": {},\n'
        '  "held": [],\n'
        '  "last_briefing_date": null\n'
        "}\n",
        encoding="utf-8",
    )
    state = load_state()
    # Empty-fingerprint legacy pending is pruned on load (in memory only).
    assert task.frontmatter.id not in state.pending

    confirm = handle_text(
        user_id=36,
        chat_id=36,
        text=f"/approve {task.frontmatter.id} confirm",
        now=datetime(2026, 6, 1, 12, 0, tzinfo=UTC),
    )
    assert (
        require(find_task_by_id(task.frontmatter.id)).frontmatter.approval == "required"
    )
    assert any("Nothing to confirm" in reply.text for reply in confirm)
    assert task.frontmatter.id not in load_state().pending


def _non_high_risk_required(title: str = "Summarise the weekly notes"):
    """Knowledge task forced to approval=required without high-risk signals."""
    task = create_task_from_text(title, task_type="knowledge")
    assert not is_high_risk(task)
    task.frontmatter.approval = "required"
    write_task_file(task.path, task.frontmatter, task.body)
    refreshed = find_task_by_id(task.frontmatter.id)
    assert refreshed is not None
    assert refreshed.frontmatter.approval == "required"
    assert not is_high_risk(refreshed)
    return refreshed


def test_non_high_risk_required_approves_in_one_step(tmp_paths):
    _settings([41])
    now = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)

    typed = _non_high_risk_required("Document the routing rules")
    replies = handle_text(
        user_id=41,
        chat_id=41,
        text=f"/approve {typed.frontmatter.id}",
        now=now,
    )
    assert any("Approved" in reply.text for reply in replies)
    assert require(find_task_by_id(typed.frontmatter.id)).frontmatter.approval == "auto"

    tapped = _non_high_risk_required("Compare research notes briefly")
    token = "a1b2c3d4"
    save_state(_token_state(token, tapped.frontmatter.id, chat_id=41, user_id=41))
    button = handle_callback(
        user_id=41,
        chat_id=41,
        data=f"a:{token}",
        now=now,
    )
    assert any("Approved" in reply.text for reply in button)
    assert (
        require(find_task_by_id(tapped.frontmatter.id)).frontmatter.approval == "auto"
    )


def test_non_high_risk_auto_approve_is_noop(tmp_paths):
    _settings([42])
    now = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
    task = create_task_from_text("Summarise the weekly notes", task_type="knowledge")
    assert task.frontmatter.approval == "auto"
    assert not is_high_risk(task)
    before = read_task_file(task.path).body

    typed = handle_text(
        user_id=42,
        chat_id=42,
        text=f"/approve {task.frontmatter.id}",
        now=now,
    )
    assert any("already allows" in reply.text.lower() for reply in typed)
    after_typed = find_task_by_id(task.frontmatter.id)
    assert after_typed is not None
    assert after_typed.frontmatter.approval == "auto"
    assert after_typed.frontmatter.status == "queued"
    assert read_task_file(after_typed.path).body == before

    token = "b2c3d4e5"
    save_state(_token_state(token, task.frontmatter.id, chat_id=42, user_id=42))
    button = handle_callback(
        user_id=42,
        chat_id=42,
        data=f"a:{token}",
        now=now,
    )
    assert any("already allows" in reply.text.lower() for reply in button)
    after_button = find_task_by_id(task.frontmatter.id)
    assert after_button is not None
    assert after_button.frontmatter.approval == "auto"
    assert read_task_file(after_button.path).body == before


def test_non_high_risk_typed_confirm_approves_but_confirm_button_needs_pending(
    tmp_paths,
):
    """Intentional asymmetry: normal tasks are one-step.

    Typed `/approve <id> confirm` is treated like a plain approve and succeeds.
    A bare Confirm tap (`c:`) with nothing pending is a safe no-op.
    """
    _settings([43])
    now = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)

    typed = _non_high_risk_required("Analyse the coverage report")
    replies = handle_text(
        user_id=43,
        chat_id=43,
        text=f"/approve {typed.frontmatter.id} confirm",
        now=now,
    )
    assert any("Approved" in reply.text for reply in replies)
    assert require(find_task_by_id(typed.frontmatter.id)).frontmatter.approval == "auto"

    button_task = _non_high_risk_required("Write up the architecture notes")
    token = "c3d4e5f6"
    save_state(_token_state(token, button_task.frontmatter.id, chat_id=43, user_id=43))
    confirm = handle_callback(
        user_id=43,
        chat_id=43,
        data=f"c:{token}",
        now=now,
    )
    assert any("Nothing to confirm" in reply.text for reply in confirm)
    unchanged = find_task_by_id(button_task.frontmatter.id)
    assert unchanged is not None
    assert unchanged.frontmatter.approval == "required"
    assert unchanged.frontmatter.status == "queued"


def test_high_risk_confirm_without_prior_approve_is_noop(tmp_paths):
    _settings([44])
    now = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
    task = create_task_from_text("send slack update to the team", task_type="ops")
    assert is_high_risk(task)
    assert task.frontmatter.approval == "required"

    typed = handle_text(
        user_id=44,
        chat_id=44,
        text=f"/approve {task.frontmatter.id} confirm",
        now=now,
    )
    assert any("Nothing to confirm" in reply.text for reply in typed)
    assert (
        require(find_task_by_id(task.frontmatter.id)).frontmatter.approval == "required"
    )

    token = "d4e5f6a7"
    save_state(_token_state(token, task.frontmatter.id, chat_id=44, user_id=44))
    button = handle_callback(
        user_id=44,
        chat_id=44,
        data=f"c:{token}",
        now=now,
    )
    assert any("Nothing to confirm" in reply.text for reply in button)
    assert (
        require(find_task_by_id(task.frontmatter.id)).frontmatter.approval == "required"
    )
    assert require(find_task_by_id(task.frontmatter.id)).frontmatter.status == "queued"


def test_confirm_at_until_boundary_succeeds_then_expires(tmp_paths):
    from datetime import timedelta

    _settings([45])
    start = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
    at_deadline = create_task_from_text("deploy to production today", task_type="ops")
    handle_text(
        user_id=45,
        chat_id=45,
        text=f"/approve {at_deadline.frontmatter.id}",
        now=start,
    )
    pending = load_state().pending[at_deadline.frontmatter.id]
    until = datetime.fromisoformat(pending.until)
    assert until.tzinfo is not None

    ok = handle_text(
        user_id=45,
        chat_id=45,
        text=f"/approve {at_deadline.frontmatter.id} confirm",
        now=until,
    )
    assert any("Approved" in reply.text for reply in ok)
    assert (
        require(find_task_by_id(at_deadline.frontmatter.id)).frontmatter.approval
        == "auto"
    )

    expired = create_task_from_text("force push the hotfix", task_type="ops")
    handle_text(
        user_id=45,
        chat_id=45,
        text=f"/approve {expired.frontmatter.id}",
        now=start,
    )
    pending_expired = load_state().pending[expired.frontmatter.id]
    until_expired = datetime.fromisoformat(pending_expired.until)
    late = until_expired + timedelta(seconds=1)
    refused = handle_text(
        user_id=45,
        chat_id=45,
        text=f"/approve {expired.frontmatter.id} confirm",
        now=late,
    )
    assert any("Nothing to confirm" in reply.text for reply in refused)
    assert (
        require(find_task_by_id(expired.frontmatter.id)).frontmatter.approval
        == "required"
    )
    assert expired.frontmatter.id not in load_state().pending


def test_load_state_prunes_malformed_and_legacy_pending(tmp_paths):
    from delegata.telegram.config import state_path

    _settings([50])
    path = state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        """
{
  "tokens": {},
  "pending": {
    "empty-fp": {"action": "approve", "until": "2099-01-01T00:00:00+00:00", "fingerprint": "", "user_id": 50},
    "bad-action": {"action": "reject", "until": "2099-01-01T00:00:00+00:00", "fingerprint": "abc", "user_id": 50},
    "bad-until": {"action": "approve", "until": "not-a-timestamp", "fingerprint": "abc", "user_id": 50},
    "no-user": {"action": "approve", "until": "2099-01-01T00:00:00+00:00", "fingerprint": "abc"},
    "ok": {"action": "approve", "until": "2099-01-01T00:00:00+00:00", "fingerprint": "abc123", "user_id": 50}
  },
  "chats": {},
  "held": [],
  "last_briefing_date": null
}
""",
        encoding="utf-8",
    )
    state = load_state()
    assert set(state.pending) == {"ok"}
    assert state.pending["ok"].user_id == 50
    # Read-only: disk still has the legacy records.
    on_disk = path.read_text(encoding="utf-8")
    assert "empty-fp" in on_disk
    assert "ok" in on_disk


def test_load_state_prunes_legacy_string_tokens(tmp_paths):
    from delegata.telegram.config import state_path

    _settings([51])
    path = state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        """
{
  "tokens": {
    "legacy01": "task-old",
    "scoped01": {
      "task_id": "task-new",
      "chat_id": 51,
      "user_id": 51,
      "created_at": "2099-01-01T00:00:00+00:00"
    },
    "expired1": {
      "task_id": "task-old",
      "chat_id": 51,
      "user_id": 51,
      "created_at": "2000-01-01T00:00:00+00:00"
    }
  },
  "pending": {},
  "chats": {},
  "held": [],
  "last_briefing_date": null
}
""",
        encoding="utf-8",
    )
    state = load_state()
    assert "legacy01" not in state.tokens
    assert "expired1" not in state.tokens
    assert "scoped01" in state.tokens
    assert state.tokens["scoped01"].task_id == "task-new"
    assert isinstance(state.tokens["scoped01"], CallbackToken)


def test_cross_chat_callback_rejects_without_deleting_owner_token(tmp_paths):
    _settings([60, 61])
    task = create_task_from_text("deploy to production now", task_type="ops")
    token = "cafebabe"
    save_state(_token_state(token, task.frontmatter.id, chat_id=60, user_id=60))

    refused = handle_callback(
        user_id=61,
        chat_id=61,
        data=f"a:{token}",
        now=datetime(2026, 6, 1, 12, 0, tzinfo=UTC),
    )
    assert any("expired" in reply.text.lower() for reply in refused)
    assert (
        require(find_task_by_id(task.frontmatter.id)).frontmatter.approval == "required"
    )
    # Owner's token must still be present and usable.
    assert token in load_state().tokens
    owner = handle_callback(
        user_id=60,
        chat_id=60,
        data=f"a:{token}",
        now=datetime(2026, 6, 1, 12, 0, 30, tzinfo=UTC),
    )
    assert any("High-risk" in reply.text or "Confirm" in reply.text for reply in owner)


def test_cross_user_pending_confirm_does_not_clear_owner(tmp_paths):
    _settings([62, 63])
    task = create_task_from_text("send billing email", task_type="ops")
    now = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
    handle_text(
        user_id=62,
        chat_id=62,
        text=f"/approve {task.frontmatter.id}",
        now=now,
    )
    pending = load_state().pending[task.frontmatter.id]
    assert pending.user_id == 62

    refused = handle_text(
        user_id=63,
        chat_id=63,
        text=f"/approve {task.frontmatter.id} confirm",
        now=datetime(2026, 6, 1, 12, 1, tzinfo=UTC),
    )
    assert any("expired" in reply.text.lower() for reply in refused)
    assert task.frontmatter.id in load_state().pending
    assert load_state().pending[task.frontmatter.id].user_id == 62
    assert (
        require(find_task_by_id(task.frontmatter.id)).frontmatter.approval == "required"
    )

    ok = handle_text(
        user_id=62,
        chat_id=62,
        text=f"/approve {task.frontmatter.id} confirm",
        now=datetime(2026, 6, 1, 12, 2, tzinfo=UTC),
    )
    assert any("Approved" in reply.text for reply in ok)
    assert require(find_task_by_id(task.frontmatter.id)).frontmatter.approval == "auto"


def test_callback_token_expires_and_rotates(tmp_paths):
    from datetime import timedelta

    from delegata.telegram.config import CALLBACK_TOKEN_TTL
    from delegata.telegram.service import _token_for

    _settings([70])
    task = create_task_from_text("deploy the canary", task_type="ops")
    now = datetime.now(tz=UTC)
    minted_at = now - CALLBACK_TOKEN_TTL - timedelta(seconds=5)
    token = "abcd1234"
    save_state(
        _token_state(
            token,
            task.frontmatter.id,
            chat_id=70,
            user_id=70,
            created_at=minted_at,
        )
    )

    replies = handle_callback(
        user_id=70,
        chat_id=70,
        data=f"a:{token}",
        now=now,
    )
    assert any("expired" in reply.text.lower() for reply in replies)
    assert token not in load_state().tokens

    state = load_state()
    fresh = _token_for(
        state,
        task.frontmatter.id,
        chat_id=70,
        user_id=70,
        now=now,
    )
    assert fresh != token
    save_state(state)
    # Same scope reuses the unexpired token.
    again = _token_for(
        state,
        task.frontmatter.id,
        chat_id=70,
        user_id=70,
        now=now + timedelta(minutes=1),
    )
    assert again == fresh
    # Different chat mints a new token.
    other = _token_for(
        state,
        task.frontmatter.id,
        chat_id=71,
        user_id=71,
        now=now + timedelta(minutes=1),
    )
    assert other != fresh


def test_callback_token_cap_keeps_newest(tmp_paths):
    from datetime import timedelta

    from delegata.telegram.config import MAX_CALLBACK_TOKENS, cap_callback_tokens

    _settings([72])
    state = BotState()
    base = datetime(2026, 1, 1, tzinfo=UTC)
    total = MAX_CALLBACK_TOKENS + 25
    for index in range(total):
        token = f"{index:08x}"
        state.tokens[token] = make_callback_token(
            f"task-{index}",
            chat_id=72,
            user_id=72,
            created_at=base + timedelta(seconds=index),
        )
    assert len(state.tokens) > MAX_CALLBACK_TOKENS
    assert cap_callback_tokens(state) is True
    assert len(state.tokens) == MAX_CALLBACK_TOKENS
    # Newest timestamps survive.
    newest = f"{(total - 1):08x}"
    oldest = f"{0:08x}"
    assert newest in state.tokens
    assert oldest not in state.tokens


def test_redaction_cache_hits_and_invalidates(tmp_paths):
    from unittest.mock import patch

    from delegata.telegram import redact as redact_mod

    _settings([80], confidential_projects=["cache-client"])
    redact_mod.clear_cache()

    with patch.object(
        redact_mod,
        "_build_sensitive_terms",
        wraps=redact_mod._build_sensitive_terms,
    ) as build:
        first = redact_mod.sensitive_terms()
        second = redact_mod.sensitive_terms()
        assert build.call_count == 1
        assert first == second

        # Registry change must invalidate.
        _write_registry(
            tmp_paths,
            {
                "cache-client": {
                    "repo": str(tmp_paths / "cache-repo"),
                    "confidential": True,
                    "aliases": ["cache-alias"],
                }
            },
        )
        (tmp_paths / "cache-repo").mkdir(exist_ok=True)
        third = redact_mod.sensitive_terms()
        assert build.call_count == 2
        assert any("cache-alias" in term.lower() for term in third)

        # New confidential work file invalidates.
        create_task_from_text(
            "Secret cache-client board pack for Q4",
            project="cache-client",
        )
        fourth = redact_mod.sensitive_terms()
        assert build.call_count == 3
        assert any("board pack" in term.lower() for term in fourth)

        redact_mod.clear_cache()
        redact_mod.sensitive_terms()
        assert build.call_count == 4


def test_redaction_cache_rebuilds_on_stat_error(tmp_paths):
    from unittest.mock import patch

    from delegata.telegram import redact as redact_mod

    _settings([81], confidential_projects=["stat-client"])
    redact_mod.clear_cache()
    redact_mod.sensitive_terms()

    with (
        patch.object(redact_mod, "_file_stat", return_value=redact_mod._STAT_ERROR),
        patch.object(
            redact_mod,
            "_build_sensitive_terms",
            wraps=redact_mod._build_sensitive_terms,
        ) as build,
    ):
        redact_mod.sensitive_terms()
        redact_mod.sensitive_terms()
        # Stat errors fail safe: never stick as a cache hit.
        assert build.call_count == 2
