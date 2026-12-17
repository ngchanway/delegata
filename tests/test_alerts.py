"""Telegram alert delivery from the outbox (#11). No network: a fake bot only."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import patch

import pytest
from delegata import notify
from delegata.markdown import write_task_file
from delegata.paths import PATHS
from delegata.tasks import create_task_from_text, find_task_by_id
from delegata.telegram.alerts import ChatThrottle, deliver_outbox, render_digest
from delegata.telegram.bot import _flush_scheduled, _markup
from delegata.telegram.config import BotState, load_state, write_settings_file
from delegata.telegram.service import (
    Outgoing,
    briefing_text,
    handle_callback,
    hold_outgoing,
)
from telegram.error import NetworkError, RetryAfter
from tests.conftest import make_task, require

T0 = datetime(2026, 6, 1, 4, 0, tzinfo=UTC)  # 12:00 in Singapore


def at(minutes: float = 0) -> datetime:
    return T0 + timedelta(minutes=minutes)


def settings(allow: list[int], **extra: object) -> None:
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


class FakeBot:
    """Records sends. ``fail`` is an exception (or list, one per call) to raise."""

    def __init__(self, fail: Any = None) -> None:
        self.sent: list[dict[str, Any]] = []
        self.calls = 0
        self._fail = fail

    async def send_message(self, **kwargs: Any) -> None:
        self.calls += 1
        fail = self._fail
        if isinstance(fail, list):
            fail = fail[self.calls - 1] if self.calls <= len(fail) else None
        if fail is not None:
            raise fail
        self.sent.append(kwargs)


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0
        self.slept: list[float] = []

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds


def throttle(clock: FakeClock | None = None) -> ChatThrottle:
    clock = clock or FakeClock()
    return ChatThrottle(clock=clock, sleep=clock.sleep)


def write_work_task(task) -> None:
    write_task_file(
        PATHS.work / f"{task.frontmatter.id}.md", task.frontmatter, task.body
    )


def buttons_of(message: dict[str, Any]) -> list[list[Any]]:
    return message["reply_markup"] or []


def outbox() -> dict[str, Any]:
    return json.loads(notify.outbox_path().read_text(encoding="utf-8"))


# --- delivery -----------------------------------------------------------------------


@pytest.mark.asyncio
async def test_run_failed_alert_goes_to_the_allow_listed_chat_only(tmp_paths):
    settings([111, 222])
    task = make_task(task_id="t1", title="Summarise notes", last_run="r1")
    notify.record_run_failed(task, "API key not valid.", now=at())
    bot = FakeBot()
    report = await deliver_outbox(bot, now=at(), throttle=throttle())
    # Private chat ids default to the user id; nobody else is addressed.
    assert sorted(m["chat_id"] for m in bot.sent) == [111, 222]
    assert bot.sent[0]["text"] == (
        "Run failed: t1 — Summarise notes\n  API key not valid."
    )
    assert report.sent == 2
    assert outbox()["events"][0]["status"] == "sent"
    # Nothing left to send on the next tick.
    again = FakeBot()
    await deliver_outbox(again, now=at(1), throttle=throttle())
    assert again.sent == []


@pytest.mark.asyncio
async def test_remembered_private_chat_id_is_used(tmp_paths):
    from delegata.telegram.config import remember_chat

    settings([111])
    remember_chat(111, 5550)
    notify.record_event(kind="run_failed", detail="x", dedup_key="k", now=at())
    bot = FakeBot()
    await deliver_outbox(bot, now=at(), throttle=throttle())
    assert [m["chat_id"] for m in bot.sent] == [5550]


@pytest.mark.asyncio
async def test_alerts_bypass_quiet_hours(tmp_paths):
    settings([111])
    midnight = datetime(2026, 6, 1, 16, 30, tzinfo=UTC)  # 00:30 SGT, quiet
    notify.record_event(kind="run_failed", detail="x", dedup_key="k", now=midnight)
    bot = FakeBot()
    await deliver_outbox(bot, now=midnight, throttle=throttle())
    assert len(bot.sent) == 1


@pytest.mark.asyncio
async def test_approval_alert_has_buttons_and_high_risk_confirm_still_applies(
    tmp_paths,
):
    settings([11])
    task = create_task_from_text("Send email to stakeholders", task_type="ops")
    notify.scan_approvals(now=at())
    bot = FakeBot()
    await deliver_outbox(bot, now=at(), throttle=throttle(), markup=_markup)
    (message,) = bot.sent
    assert message["text"].startswith(f"Approval needed: {task.frontmatter.id}")
    approve, reject = message["reply_markup"].inline_keyboard[0]
    assert (approve.text, reject.text) == ("Approve", "Reject")
    assert approve.callback_data.startswith("a:")

    # Pressing Approve on an ops task asks for confirmation; it does not approve.
    replies = handle_callback(
        user_id=11, chat_id=11, data=approve.callback_data, now=at(1)
    )
    assert "confirm" in replies[0].text.lower()
    still = require(find_task_by_id(task.frontmatter.id))
    assert still.frontmatter.approval == "required"


@pytest.mark.asyncio
async def test_reject_button_from_an_alert_blocks_the_task(tmp_paths):
    settings([11])
    task = create_task_from_text("Send email to stakeholders", task_type="ops")
    notify.scan_approvals(now=at())
    bot = FakeBot()
    await deliver_outbox(bot, now=at(), throttle=throttle(), markup=_markup)
    reject = bot.sent[0]["reply_markup"].inline_keyboard[0][1]
    handle_callback(user_id=11, chat_id=11, data=reject.callback_data, now=at(1))
    assert require(find_task_by_id(task.frontmatter.id)).frontmatter.status == "blocked"


@pytest.mark.asyncio
async def test_stale_approval_alert_is_skipped(tmp_paths):
    settings([11])
    task = make_task(task_id="gate", approval="required")
    write_work_task(task)
    notify.scan_approvals(now=at())
    task.frontmatter.approval = "auto"  # approved before the bot's next tick
    write_work_task(task)
    bot = FakeBot()
    report = await deliver_outbox(bot, now=at(1), throttle=throttle())
    assert bot.sent == [] and report.skipped == 1
    assert outbox()["events"][0]["status"] == "skipped"


@pytest.mark.asyncio
async def test_alerts_in_one_tick_merge_into_one_numbered_digest(tmp_paths):
    settings([11])
    for i in range(3):
        write_work_task(
            make_task(task_id=f"gate-{i}", title=f"Job {i}", approval="required")
        )
    notify.record_run_failed(
        make_task(task_id="bad", title="Bad one", last_run="r"), "boom", now=at()
    )
    notify.scan_approvals(now=at())
    bot = FakeBot()
    await deliver_outbox(bot, now=at(), throttle=throttle(), markup=_markup)
    assert len(bot.sent) == 1
    text = bot.sent[0]["text"]
    assert text.startswith("Delegata alerts (4)\n1. Run failed: bad — Bad one")
    assert "2. Approval needed: gate-0 — Job 0" in text
    labels = [
        b.text for row in bot.sent[0]["reply_markup"].inline_keyboard for b in row
    ]
    assert labels == [
        "Approve 2",
        "Reject 2",
        "Approve 3",
        "Reject 3",
        "Approve 4",
        "Reject 4",
    ]


@pytest.mark.asyncio
async def test_digest_caps_buttons_and_points_at_list(tmp_paths):
    settings([11])
    for i in range(7):
        write_work_task(make_task(task_id=f"gate-{i}", approval="required"))
    notify.scan_approvals(now=at())
    bot = FakeBot()
    await deliver_outbox(bot, now=at(), throttle=throttle(), markup=_markup)
    rows = bot.sent[0]["reply_markup"].inline_keyboard
    assert len(rows) == 5
    assert "2 more waiting. Send /list to see them." in bot.sent[0]["text"]


@pytest.mark.asyncio
async def test_confidential_alerts_are_generic_and_buttons_carry_no_ids(tmp_paths):
    settings([11], confidential_projects=["client-alpha"])
    secret = make_task(
        task_id="2026-06-01-acme-merger",
        title="Acme merger",
        approval="required",
        project="client-alpha",
    )
    write_work_task(secret)
    write_work_task(make_task(task_id="plain", title="Plain job", approval="required"))
    notify.scan_approvals(now=at())
    notify.record_run_failed(
        make_task(
            task_id="2026-06-01-acme-fail",
            title="Acme fail",
            project="client-alpha",
            last_run="r",
        ),
        "Acme broke",
        now=at(),
    )
    raw = notify.outbox_path().read_text(encoding="utf-8")
    # Titles and error text are never stored. The id is (it keys the task).
    assert "Acme merger" not in raw and "Acme fail" not in raw
    assert "Acme broke" not in raw
    bot = FakeBot()
    await deliver_outbox(bot, now=at(), throttle=throttle(), markup=_markup)
    text = bot.sent[0]["text"]
    assert "Acme" not in text and "acme" not in text.lower()
    assert "A confidential task needs approval. Details stay on this machine." in text
    assert "A run failed on a confidential task." in text
    assert "plain — Plain job" in text
    for row in bot.sent[0]["reply_markup"].inline_keyboard:
        for button in row:
            assert "acme" not in button.text.lower()


def test_text_naming_a_confidential_term_is_withheld_line_by_line(tmp_paths):
    settings([11], confidential_projects=["client-alpha"])
    ok = notify.Event("1", "run_failed", "plain", "Fine", "all good", "k1", "")
    leaky = notify.Event("2", "run_failed", "x", "client-alpha plan", "d", "k2", "")
    out = render_digest([(ok, None), (leaky, None)], BotState(), chat_id=11)
    assert "plain — Fine" in out.text
    assert "client-alpha" not in out.text
    assert "This update is about a confidential project." in out.text


@pytest.mark.asyncio
async def test_reminder_alert_has_approve_reject_buttons(tmp_paths):
    settings([11])
    task = create_task_from_text("Send email to stakeholders", task_type="ops")
    notify.scan_approvals(now=at())
    notify.scan_approvals(now=at(4 * 60))
    # Deliver only the reminder (waiting was already "sent" by marking).
    box = outbox()
    for event in box["events"]:
        if event["kind"] == "approval_waiting":
            event["status"] = "sent"
            event["sent_at"] = notify._stamp(at())
    notify.outbox_path().write_text(json.dumps(box), encoding="utf-8")

    bot = FakeBot()
    await deliver_outbox(bot, now=at(4 * 60), throttle=throttle(), markup=_markup)
    (message,) = bot.sent
    assert message["text"].startswith(f"Approval reminder: {task.frontmatter.id}")
    assert "Still waiting after 4h" in message["text"]
    approve, reject = message["reply_markup"].inline_keyboard[0]
    assert (approve.text, reject.text) == ("Approve", "Reject")

    replies = handle_callback(
        user_id=11, chat_id=11, data=approve.callback_data, now=at(4 * 60 + 1)
    )
    assert "confirm" in replies[0].text.lower()
    still = require(find_task_by_id(task.frontmatter.id))
    assert still.frontmatter.approval == "required"


@pytest.mark.asyncio
async def test_timeout_alert_has_no_buttons_and_confidential_redacts(tmp_paths):
    settings([11], confidential_projects=["client-alpha"])
    secret = make_task(
        task_id="2026-06-01-acme-deal",
        title="Acme deal",
        approval="required",
        project="client-alpha",
    )
    plain = make_task(task_id="plain", title="Plain job", approval="required")
    write_work_task(secret)
    write_work_task(plain)
    notify.scan_approvals(now=at())
    notify.scan_approvals(now=at(24 * 60))
    raw = notify.outbox_path().read_text(encoding="utf-8")
    assert "Acme" not in raw

    bot = FakeBot()
    await deliver_outbox(bot, now=at(24 * 60), throttle=throttle(), markup=_markup)
    text = bot.sent[0]["text"]
    assert "Acme" not in text and "acme" not in text.lower()
    assert "A confidential task's approval timed out and stays blocked." in text
    assert "Approval timed out: plain — Plain job" in text
    # Timeout alerts are informational; no Approve/Reject on a blocked task.
    markup = bot.sent[0]["reply_markup"]
    assert markup is None or markup.inline_keyboard == []


@pytest.mark.asyncio
async def test_stale_reminder_is_skipped_after_approve(tmp_paths):
    settings([11])
    task = make_task(task_id="gate", approval="required")
    write_work_task(task)
    notify.scan_approvals(now=at())
    notify.scan_approvals(now=at(4 * 60))
    box = outbox()
    for event in box["events"]:
        if event["kind"] == "approval_waiting":
            event["status"] = "sent"
            event["sent_at"] = notify._stamp(at())
    notify.outbox_path().write_text(json.dumps(box), encoding="utf-8")

    task.frontmatter.approval = "auto"
    write_work_task(task)
    bot = FakeBot()
    report = await deliver_outbox(bot, now=at(4 * 60 + 1), throttle=throttle())
    assert bot.sent == [] and report.skipped == 1
    assert outbox()["events"][-1]["status"] == "skipped"


# --- failure handling -----------------------------------------------------------------


@pytest.mark.asyncio
async def test_failed_send_is_retried_with_backoff_then_goes_dead(tmp_paths):
    settings([11])
    notify.record_run_failed(make_task(task_id="t1", last_run="r"), "boom", now=at())
    bot = FakeBot(fail=NetworkError("down"))
    now = at()
    for expected_wait in (1, 5, 30, 30):
        report = await deliver_outbox(bot, now=now, throttle=throttle())
        assert report.failed == 1 and report.died == []
        assert await deliver_outbox(bot, now=now, throttle=throttle()) is not None
        now += timedelta(minutes=expected_wait)
    # Calls so far: one per due tick (the immediate re-check had nothing due).
    assert bot.calls == 4
    report = await deliver_outbox(bot, now=now, throttle=throttle())
    assert [e.kind for e in report.died] == ["run_failed"]
    box = outbox()
    assert box["dead"][0]["last_error_type"] == "NetworkError"
    assert box["last_failure"]["error_type"] == "NetworkError"
    log = (PATHS.logs / "telegram.log").read_text(encoding="utf-8")
    assert "error=NetworkError" in log and "down" not in log


@pytest.mark.asyncio
async def test_notifier_failed_is_delivered_once_telegram_recovers(tmp_paths):
    settings([11])
    notify.record_run_failed(make_task(task_id="t1", last_run="r"), "boom", now=at())
    down = FakeBot(fail=NetworkError("down"))
    now = at()
    for _ in range(5):
        await deliver_outbox(down, now=now, throttle=throttle())
        now += timedelta(minutes=31)
    up = FakeBot()
    await deliver_outbox(up, now=now, throttle=throttle())
    (message,) = up.sent
    assert message["text"].startswith("Alert not delivered: run_failed alert for t1")
    assert "NetworkError" in message["text"]


@pytest.mark.asyncio
async def test_retry_after_is_honoured_and_not_counted(tmp_paths):
    settings([11])
    notify.record_event(kind="run_failed", detail="x", dedup_key="k", now=at())
    bot = FakeBot(fail=RetryAfter(90))
    await deliver_outbox(bot, now=at(), throttle=throttle())
    stored = outbox()["events"][0]
    assert stored["attempts"] == 0
    assert require(notify._parse(stored["next_attempt"])) - at() == timedelta(
        seconds=90
    )
    # Not due before the wait is over, due right after.
    quiet = FakeBot()
    await deliver_outbox(quiet, now=at(1), throttle=throttle())
    assert quiet.sent == []
    await deliver_outbox(quiet, now=at(1.6), throttle=throttle())
    assert len(quiet.sent) == 1


@pytest.mark.asyncio
async def test_one_chat_failing_does_not_resend_to_the_other(tmp_paths):
    settings([111, 222])
    notify.record_event(kind="run_failed", detail="x", dedup_key="k", now=at())

    class Selective(FakeBot):
        async def send_message(self, **kwargs: Any) -> None:
            if kwargs["chat_id"] == 222 and self.calls < 2:
                self.calls += 1
                raise NetworkError("x")
            await super().send_message(**kwargs)

    bot = Selective()
    await deliver_outbox(bot, now=at(), throttle=throttle())
    assert [m["chat_id"] for m in bot.sent] == [111]
    await deliver_outbox(bot, now=at(2), throttle=throttle())
    assert [m["chat_id"] for m in bot.sent] == [111, 222]
    assert outbox()["events"][0]["status"] == "sent"


@pytest.mark.asyncio
async def test_empty_allow_list_sends_nothing_and_is_recorded(tmp_paths):
    notify.record_event(kind="run_failed", detail="x", dedup_key="k", now=at())
    bot = FakeBot()
    await deliver_outbox(bot, now=at(), throttle=throttle())
    assert bot.calls == 0
    assert outbox()["last_failure"]["error_type"] == "NoRecipients"
    assert outbox()["events"][0]["status"] == "pending"


@pytest.mark.asyncio
async def test_invalid_settings_do_not_crash_delivery(tmp_paths):
    (PATHS.home / "telegram.yaml").write_text("allowlist: [abc]\n", encoding="utf-8")
    notify.record_event(kind="run_failed", detail="x", dedup_key="k", now=at())
    bot = FakeBot()
    await deliver_outbox(bot, now=at(), throttle=throttle())
    assert bot.calls == 0
    assert outbox()["last_failure"]["kind"] == "settings"


@pytest.mark.asyncio
async def test_unreadable_outbox_does_not_crash_delivery(tmp_paths):
    settings([11])
    with patch("delegata.notify.claim_due", side_effect=OSError("disk")):
        report = await deliver_outbox(FakeBot(), now=at(), throttle=throttle())
    assert report.sent == 0


# --- throttle ------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_throttle_spaces_sends_to_one_chat_by_a_second():
    clock = FakeClock()
    limiter = throttle(clock)
    await limiter.wait(1)
    await limiter.wait(2)  # a different chat is independent
    assert clock.slept == []
    clock.now += 0.25
    await limiter.wait(1)
    assert clock.slept == [pytest.approx(0.75)]
    clock.now += 5
    await limiter.wait(1)
    assert clock.slept == [pytest.approx(0.75)]


@pytest.mark.asyncio
async def test_delivery_waits_between_sends_to_the_same_chat(tmp_paths):
    settings([11])
    clock = FakeClock()
    limiter = throttle(clock)
    await limiter.wait(11)  # e.g. the briefing just went out
    notify.record_event(kind="run_failed", detail="x", dedup_key="k", now=at())
    await deliver_outbox(FakeBot(), now=at(), throttle=limiter)
    assert clock.slept == [pytest.approx(1.0)]


# --- held messages and briefing (the "cleared before sent" bug) ---------------------------


@pytest.mark.asyncio
async def test_failed_send_keeps_held_message_and_briefing_for_retry(tmp_paths):
    settings([5])
    night = datetime(2026, 6, 1, 15, 30, tzinfo=UTC)  # 23:30 SGT
    assert hold_outgoing(5, Outgoing("Parked reply", urgent=False), now=night)
    morning = datetime(2026, 6, 2, 0, 30, tzinfo=UTC)  # 08:30 SGT
    down = FakeBot(fail=NetworkError("down"))
    with (
        patch("delegata.telegram.bot.scheduled_messages") as scheduled,
        patch("delegata.telegram.service.briefing_text", return_value="Briefing"),
    ):
        from delegata.telegram.service import scheduled_messages as real

        scheduled.side_effect = lambda: real(now=morning)
        await _flush_scheduled(down, throttle())
        state = load_state()
        assert [h.text for h in state.held] == ["Parked reply"]
        assert state.held[0].attempts == 1
        assert state.last_briefing_date is None  # not marked sent
        up = FakeBot()
        await _flush_scheduled(up, throttle())
    assert [m["text"] for m in up.sent] == ["Parked reply", "Briefing"]
    state = load_state()
    assert state.held == [] and state.last_briefing_date is not None


@pytest.mark.asyncio
async def test_held_message_dropped_after_five_failures_is_made_visible(tmp_paths):
    settings([5])
    night = datetime(2026, 6, 1, 15, 30, tzinfo=UTC)
    hold_outgoing(5, Outgoing("Parked reply", urgent=False), now=night)
    morning = datetime(2026, 6, 2, 0, 30, tzinfo=UTC)
    down = FakeBot(fail=NetworkError("down"))
    with (
        patch("delegata.telegram.bot.scheduled_messages") as scheduled,
        patch("delegata.telegram.service.briefing_due", return_value=False),
    ):
        from delegata.telegram.service import scheduled_messages as real

        scheduled.side_effect = lambda: real(now=morning)
        for _ in range(5):
            await _flush_scheduled(down, throttle())
    assert load_state().held == []
    (event,) = outbox()["events"]
    assert event["kind"] == "notifier_failed"
    assert "held Telegram message could not be delivered" in event["detail"]


def test_old_state_files_without_held_ids_still_load(tmp_paths):
    (PATHS.home / "telegram-state.json").write_text(
        json.dumps({"held": [{"chat_id": 5, "text": "old", "buttons": []}]}),
        encoding="utf-8",
    )
    held = load_state().held
    assert held[0].text == "old" and held[0].id and held[0].attempts == 0


def test_telegram_briefing_shows_alert_failures(tmp_paths):
    assert "Alerts failing" not in briefing_text()
    event = notify.record_event(
        kind="run_failed", detail="x", dedup_key="k", now=datetime.now(tz=UTC)
    )
    assert event is not None
    for _ in range(5):
        notify.record_delivery(
            delivered={},
            failures={event.id: notify.SendFailure("Forbidden")},
            targets=[1],
            now=datetime.now(tz=UTC),
        )
    assert "Alerts failing: 1 undelivered (last error: Forbidden)" in briefing_text()


# --- at-least-once: a crash between send and bookkeeping ------------------------------


class Crash(Exception):
    pass


def crash_on_call(n: int):
    """A record_delivery stand-in that behaves normally except on call ``n``."""
    real = notify.record_delivery
    calls = {"count": 0}

    def wrapper(**kwargs: Any) -> list[notify.Event]:
        calls["count"] += 1
        if calls["count"] == n:
            raise Crash("process died before bookkeeping")
        return real(**kwargs)

    return wrapper


@pytest.mark.asyncio
async def test_crash_after_send_resends_that_digest_once_then_marks_sent(tmp_paths):
    settings([11])
    notify.record_run_failed(make_task(task_id="t1", last_run="r"), "boom", now=at())
    first = FakeBot()
    with (
        patch("delegata.notify.record_delivery", crash_on_call(1)),
        pytest.raises(Crash),
    ):
        await deliver_outbox(first, now=at(), throttle=throttle())
    assert len(first.sent) == 1  # Telegram accepted it
    assert outbox()["events"][0]["status"] == "pending"  # but nothing was saved

    second = FakeBot()
    await deliver_outbox(second, now=at(1), throttle=throttle())
    assert len(second.sent) == 1  # the one intended duplicate
    assert second.sent[0]["text"] == first.sent[0]["text"]
    assert outbox()["events"][0]["status"] == "sent"
    assert outbox()["events"][0]["attempts"] == 0  # a crash is not a failed attempt

    third = FakeBot()
    await deliver_outbox(third, now=at(2), throttle=throttle())
    assert third.sent == []


@pytest.mark.asyncio
async def test_crash_mid_tick_does_not_resend_to_chats_already_recorded(tmp_paths):
    settings([111, 222])
    notify.record_event(kind="run_failed", detail="x", dedup_key="k", now=at())
    first = FakeBot()
    # Chat 111 is sent and recorded; the crash hits after chat 222's send.
    with (
        patch("delegata.notify.record_delivery", crash_on_call(2)),
        pytest.raises(Crash),
    ):
        await deliver_outbox(first, now=at(), throttle=throttle())
    assert [m["chat_id"] for m in first.sent] == [111, 222]
    assert outbox()["events"][0]["delivered_to"] == [111]

    second = FakeBot()
    await deliver_outbox(second, now=at(1), throttle=throttle())
    assert [m["chat_id"] for m in second.sent] == [222]
    assert outbox()["events"][0]["status"] == "sent"

    third = FakeBot()
    await deliver_outbox(third, now=at(2), throttle=throttle())
    assert third.sent == []


@pytest.mark.asyncio
async def test_a_failure_on_every_chat_still_counts_one_attempt_per_tick(tmp_paths):
    settings([111, 222])
    notify.record_event(kind="run_failed", detail="x", dedup_key="k", now=at())
    report = await deliver_outbox(
        FakeBot(fail=NetworkError("down")), now=at(), throttle=throttle()
    )
    assert report.failed == 1 and report.sent == 0
    stored = outbox()["events"][0]
    assert stored["attempts"] == 1
    assert require(notify._parse(stored["next_attempt"])) - at() == timedelta(minutes=1)


@pytest.mark.asyncio
async def test_partial_success_keeps_the_event_pending_and_counts_the_failure(
    tmp_paths,
):
    settings([111, 222])
    notify.record_event(kind="run_failed", detail="x", dedup_key="k", now=at())
    bot = FakeBot(fail=[None, NetworkError("down")])
    report = await deliver_outbox(bot, now=at(), throttle=throttle())
    assert report.sent == 1 and report.failed == 1
    stored = outbox()["events"][0]
    assert stored["status"] == "pending"
    assert stored["delivered_to"] == [111] and stored["attempts"] == 1


@pytest.mark.asyncio
async def test_alert_callback_tokens_are_chat_scoped(tmp_paths):
    settings([11, 12])
    task = create_task_from_text("Send email to stakeholders", task_type="ops")
    # Remember each user's private chat so alerts resolve user_id.
    from delegata.telegram.config import remember_chat

    remember_chat(11, 11)
    remember_chat(12, 12)
    notify.scan_approvals(now=at())
    bot = FakeBot()
    await deliver_outbox(bot, now=at(), throttle=throttle(), markup=_markup)
    assert len(bot.sent) == 2
    # Each chat gets its own token entry for the same task.
    state = load_state()
    scoped = [
        entry for entry in state.tokens.values() if entry.task_id == task.frontmatter.id
    ]
    chats = {entry.chat_id for entry in scoped}
    assert chats == {11, 12}
    # User 12 cannot use user 11's button; user 11's token stays.
    row = bot.sent[0]["reply_markup"].inline_keyboard[0]
    approve = row[0].callback_data
    owner_chat = bot.sent[0]["chat_id"]
    other = 12 if owner_chat == 11 else 11
    refused = handle_callback(user_id=other, chat_id=other, data=approve, now=at(1))
    assert any("expired" in reply.text.lower() for reply in refused)
    assert approve.split(":", 1)[1] in load_state().tokens
    still = require(find_task_by_id(task.frontmatter.id))
    assert still.frontmatter.approval == "required"
