"""Send queued alerts (``delegata/notify.py``) to allow-listed private chats.

Only the bot process runs this. It reads the outbox, builds one digest per chat,
sends it at most once a second per chat, and records the outcome so failures are
retried and then made visible. Failure and approval alerts ignore quiet hours:
that is the point of them.
"""

from __future__ import annotations

import asyncio
import time
import warnings
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from .. import notify
from ..tasks import find_task_by_id
from ..types import TaskFile
from .config import (
    BotState,
    load_settings,
    load_state,
    save_state,
    target_chat_ids,
    user_id_for_chat,
)
from .log import log_event
from .redact import redact_text, task_is_confidential
from .service import Button, Outgoing, _clip, _guard, _token_for

MIN_SEND_INTERVAL = 1.0
MAX_APPROVAL_BUTTONS = 5

Markup = Callable[[list[list[Button]]], Any]


class ChatThrottle:
    """At most one message per second per chat (Telegram's documented limit)."""

    def __init__(
        self,
        interval: float = MIN_SEND_INTERVAL,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self.interval = interval
        self._clock = clock
        self._sleep = sleep
        self._last: dict[int, float] = {}

    async def wait(self, chat_id: int) -> None:
        last = self._last.get(chat_id)
        if last is not None:
            remaining = self.interval - (self._clock() - last)
            if remaining > 0:
                await self._sleep(remaining)
        self._last[chat_id] = self._clock()


@dataclass
class DeliveryReport:
    sent: int = 0
    skipped: int = 0
    failed: int = 0
    died: list[notify.Event] = field(default_factory=list)


def _still_relevant(event: notify.Event) -> tuple[bool, TaskFile | None]:
    """Drop stale approval alerts once the task is approved, gone, or moved on."""
    task = find_task_by_id(event.task_id) if event.task_id else None
    if event.kind in notify.APPROVAL_ACTIONABLE_KINDS:
        if task is None:
            return False, None
        ok = (
            task.frontmatter.approval == "required"
            and task.frontmatter.status == "queued"
        )
        return ok, task
    if event.kind == notify.KIND_APPROVAL_TIMEOUT:
        # Informational: still send unless the task was approved or removed first.
        if task is None:
            return False, None
        return task.frontmatter.approval == "required", task
    return True, task


def _line(event: notify.Event, task: TaskFile | None) -> str:
    hidden = event.confidential or (task is not None and task_is_confidential(task))
    if hidden:
        if event.kind == notify.KIND_APPROVAL_WAITING:
            return "A confidential task needs approval. Details stay on this machine."
        if event.kind == notify.KIND_APPROVAL_REMINDER:
            return (
                "A confidential task still needs approval. "
                "Details stay on this machine."
            )
        if event.kind == notify.KIND_APPROVAL_TIMEOUT:
            return (
                "A confidential task's approval timed out and stays blocked. "
                "Details stay on this machine."
            )
        if event.kind == notify.KIND_RUN_FAILED:
            return "A run failed on a confidential task. Details stay on this machine."
        return "An alert about a confidential task was not delivered."
    title = f" — {event.title}" if event.title else ""
    if event.kind == notify.KIND_APPROVAL_WAITING:
        return f"Approval needed: {event.task_id}{title}"
    if event.kind == notify.KIND_APPROVAL_REMINDER:
        note = f"\n  {event.detail}" if event.detail else ""
        return f"Approval reminder: {event.task_id}{title}{note}"
    if event.kind == notify.KIND_APPROVAL_TIMEOUT:
        note = f"\n  {event.detail}" if event.detail else ""
        return f"Approval timed out: {event.task_id}{title}{note}"
    if event.kind == notify.KIND_RUN_FAILED:
        reason = f"\n  {event.detail}" if event.detail else ""
        return f"Run failed: {event.task_id}{title}{reason}"
    if event.kind == notify.KIND_DAILY_SPEND_CAP:
        note = f"\n  {event.detail}" if event.detail else ""
        return f"Daemon daily spend cap{title}{note}"
    return f"Alert not delivered: {event.detail}"


def render_digest(
    items: list[tuple[notify.Event, TaskFile | None]],
    state: BotState,
    *,
    chat_id: int,
    settings=None,
    now: datetime | None = None,
) -> Outgoing:
    """One message for the alerts due now, with Approve/Reject for waiting tasks.

    Waiting and reminder alerts carry buttons. Timeout alerts do not (the task is
    already blocked; reopen then approve). A single alert reads as a plain
    message. Several become a numbered digest and the buttons say which line
    they act on, so a button never reveals a task id.

    Callback tokens are scoped to ``chat_id`` (and the remembered user when
    known) so another allow-listed chat cannot reuse the same button.
    """
    settings = settings or load_settings()
    owner_id = user_id_for_chat(state, chat_id)
    numbered = len(items) > 1
    lines: list[str] = []
    buttons: list[list[Button]] = []
    skipped_buttons = 0
    for index, (event, task) in enumerate(items, start=1):
        text = redact_text(_line(event, task), settings=settings)
        lines.append(f"{index}. {text}" if numbered else text)
        if event.kind not in notify.APPROVAL_ACTIONABLE_KINDS or task is None:
            continue
        if len(buttons) >= MAX_APPROVAL_BUTTONS:
            skipped_buttons += 1
            continue
        token = _token_for(
            state,
            task.frontmatter.id,
            chat_id=chat_id,
            user_id=owner_id,
            now=now,
        )
        suffix = f" {index}" if numbered else ""
        buttons.append(
            [
                Button(f"Approve{suffix}", f"a:{token}"),
                Button(f"Reject{suffix}", f"r:{token}"),
            ]
        )
    if skipped_buttons:
        lines.append(f"{skipped_buttons} more waiting. Send /list to see them.")
    header = f"Delegata alerts ({len(items)})\n" if numbered else ""
    body = _guard(Outgoing(text=header + "\n".join(lines), urgent=True), settings)
    # _guard swaps the whole text for a generic notice if anything sensitive is
    # left; the buttons then stay, and they carry no id or title.
    return Outgoing(text=_clip(body.text), buttons=buttons, urgent=True)


def _retry_after(exc: BaseException) -> float | None:
    """Seconds Telegram asked us to wait (HTTP 429), or None for other errors."""
    with warnings.catch_warnings():
        # python-telegram-bot 22.2+ warns that retry_after will become a timedelta.
        warnings.simplefilter("ignore")
        value: Any = getattr(exc, "retry_after", None)
    if value is None:
        return None
    if isinstance(value, timedelta):
        return value.total_seconds()
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


async def deliver_outbox(
    bot: Any,
    *,
    now: datetime | None = None,
    throttle: ChatThrottle | None = None,
    markup: Markup | None = None,
) -> DeliveryReport:
    """Send what is due. Send problems are recorded in the outbox.

    An outbox write error after a send propagates to the bot's tick, which logs
    it; the unrecorded send is then repeated on the next tick (at-least-once).
    """
    report = DeliveryReport()
    throttle = throttle or ChatThrottle()
    try:
        due = notify.claim_due(now)
    except Exception as exc:  # noqa: BLE001
        log_event(f"outbox read failed error={type(exc).__name__}")
        return report
    if not due:
        return report
    try:
        settings = load_settings()
        chats = target_chat_ids(settings)
    except (ValueError, OSError) as exc:
        log_event(f"alerts need valid settings error={type(exc).__name__}")
        notify.note_failure(type(exc).__name__, "settings", now)
        return report
    if not chats:
        log_event("alerts waiting: allow-list is empty")
        notify.note_failure("NoRecipients", "settings", now)
        return report

    live: list[tuple[notify.Event, TaskFile | None]] = []
    stale: list[str] = []
    for event in due:
        relevant, task = _still_relevant(event)
        if relevant:
            live.append((event, task))
        else:
            stale.append(event.id)
    if stale:
        notify.mark_skipped(stale, "approval alert no longer applies", now)
        report.skipped = len(stale)

    # Delivery is at-least-once (see notify.record_delivery). Each successful
    # send is saved straight away, so a crash mid-tick repeats at most the digest
    # of the chat being sent to, not every chat already done. Failures are saved
    # once at the end, so a failure counts as one attempt per tick however many
    # chats it hit.
    failures: dict[str, notify.SendFailure] = {}
    for chat_id in chats:
        todo = [(e, t) for e, t in live if chat_id not in e.delivered_to]
        if not todo:
            continue
        # Load, build buttons and save in one synchronous step: other bot
        # handlers share this state file and may run while we await the send.
        state = load_state()
        outgoing = render_digest(
            todo, state, chat_id=chat_id, settings=settings, now=now
        )
        save_state(state)
        await throttle.wait(chat_id)
        try:
            await bot.send_message(
                chat_id=chat_id,
                text=outgoing.text,
                reply_markup=markup(outgoing.buttons) if markup else None,
            )
        except Exception as exc:  # noqa: BLE001 - every failure is recorded
            kind = type(exc).__name__
            log_event(f"alert send failed chat_id={chat_id} error={kind}")
            failure = notify.SendFailure(kind, _retry_after(exc))
            for event, _task in todo:
                failures.setdefault(event.id, failure)
        else:
            notify.record_delivery(
                delivered={chat_id: [e.id for e, _t in todo]},
                failures={},
                targets=chats,
                now=now,
            )
            report.sent += len(todo)
    report.failed = len(failures)
    if failures:
        report.died = notify.record_delivery(
            delivered={}, failures=failures, targets=chats, now=now
        )
    for event in report.died:
        log_event(
            f"alert dead id={event.id} kind={event.kind} error={event.last_error_type}"
        )
    return report


__all__ = [
    "ChatThrottle",
    "DeliveryReport",
    "deliver_outbox",
    "render_digest",
]
