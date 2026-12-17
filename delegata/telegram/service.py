"""Turn handling for the Telegram bot. Policy functions stay in charge."""

from __future__ import annotations

import re
import secrets
from dataclasses import dataclass, field
from datetime import UTC, datetime

from ..approvals import briefing_lines, task_fingerprint, telegram_actor
from ..markdown import write_task_file
from ..policy import task_blocked_by_policy
from ..tasks import (
    approve_task,
    create_task_from_text,
    find_task_by_id,
    list_work_tasks,
    reject_task,
    reopen_task,
)
from ..types import TaskFile
from .config import (
    CONFIRM_TTL,
    BotState,
    CallbackToken,
    HeldMessage,
    PendingConfirm,
    TelegramSettings,
    callback_token_expired,
    callback_token_matches,
    cap_callback_tokens,
    load_settings,
    load_state,
    make_callback_token,
    pending_is_current,
    pending_owned_by,
    prune_expired_pending,
    prune_expired_tokens,
    remember_chat,
    save_state,
    target_chat_ids,
)
from .fallback import intent_from_model
from .log import log_event
from .parse import Intent, parse_intent
from .quiet import briefing_due, in_quiet_hours, local_date, should_deliver
from .redact import (
    redact_text,
    task_is_confidential,
)
from .risk import is_high_risk

HELP = (
    "Delegata on Telegram.\n"
    "/new <text> — queue a task\n"
    "/tasks — list work\n"
    "/approve <id> — approve (high-risk asks you to confirm)\n"
    "/reject <id> — reject\n"
    "/retry <id> — queue a blocked or finished task again\n"
    "/briefing — today's summary\n"
    "Plain language works too. English voice notes are transcribed on this "
    "machine. Approval still follows policy; nothing is sent for you."
)

_CALLBACK = re.compile(r"^([arcyx]):([0-9a-f]{8})$")
_LIST_LIMIT = 10


@dataclass
class Button:
    text: str
    callback_data: str


@dataclass
class Outgoing:
    text: str
    buttons: list[list[Button]] = field(default_factory=list)
    urgent: bool = True


# A held message that still cannot be sent after this many ticks is dropped.
MAX_HELD_ATTEMPTS = 5


@dataclass
class ScheduledMessage:
    chat_id: int
    text: str
    buttons: list[list[dict[str, str]]] = field(default_factory=list)
    # "held" (a reply parked during quiet hours) or "briefing".
    kind: str = "held"
    held_id: str = ""


def _pending_key(task_id: str) -> str:
    """One pending approval record per task, shared by text and buttons."""
    return task_id


def _now(moment: datetime | None) -> datetime:
    if moment is None:
        return datetime.now(tz=UTC)
    if moment.tzinfo is None:
        return moment.replace(tzinfo=UTC)
    return moment


def gate(user_id: int, chat_id: int, chat_type: str, kind: str) -> bool:
    """True when this private, allow-listed user may proceed.

    Everyone else is ignored. The log records the id and the kind of update,
    not the message text.
    """
    if chat_type != "private":
        log_event(f"ignored user_id={user_id} chat_id={chat_id} kind=non-private")
        return False
    try:
        settings = load_settings()
    except (ValueError, OSError):
        log_event("settings error")
        return False
    if user_id not in settings.allowlist:
        log_event(f"ignored user_id={user_id} chat_id={chat_id} kind={kind}")
        return False
    remember_chat(user_id, chat_id)
    return True


def should_classify(user_id: int, chat_type: str, text: str) -> bool:
    """True only for an allow-listed private chat the parser does not understand."""
    if chat_type != "private":
        return False
    try:
        settings = load_settings()
    except (ValueError, OSError):
        return False
    if user_id not in settings.allowlist or not settings.model_fallback:
        return False
    return parse_intent(text).kind == "unknown"


def readiness_error(settings: TelegramSettings | None = None) -> str | None:
    try:
        settings = settings or load_settings()
    except ValueError as exc:
        return str(exc)
    from .config import bot_token

    if not bot_token():
        return (
            "TELEGRAM_BOT_TOKEN is not set. "
            "Run: delegata telegram setup --token <token> --allow <user-id>"
        )
    if not settings.allowlist:
        return (
            "Telegram allow-list is empty. The bot refuses to start so it "
            "cannot answer strangers. "
            "Run: delegata telegram setup --allow <user-id>"
        )
    try:
        from .quiet import parse_hhmm, zone

        zone(settings)
        parse_hhmm(settings.briefing_time)
        parse_hhmm(settings.quiet_start)
        parse_hhmm(settings.quiet_end)
    except ValueError as exc:
        return str(exc)
    return None


def _clip(text: str) -> str:
    if len(text) <= 4000:
        return text
    return text[:3980] + "\n…(truncated)"


def _guard(outgoing: Outgoing, settings: TelegramSettings) -> Outgoing:
    safe = redact_text(outgoing.text, settings=settings)
    if safe == outgoing.text:
        return Outgoing(
            text=_clip(outgoing.text),
            buttons=outgoing.buttons,
            urgent=outgoing.urgent,
        )
    return Outgoing(text=safe, buttons=outgoing.buttons, urgent=outgoing.urgent)


def _token_for(
    state: BotState,
    task_id: str,
    *,
    chat_id: int,
    user_id: int | None = None,
    now: datetime | None = None,
) -> str:
    """Return a chat-scoped callback token, reusing an unexpired match when possible."""
    moment = _now(now)
    for token, existing in state.tokens.items():
        if existing.task_id != task_id:
            continue
        if existing.chat_id != chat_id:
            continue
        if (
            user_id is not None
            and existing.user_id is not None
            and existing.user_id != user_id
        ):
            continue
        if callback_token_expired(existing, moment):
            continue
        return token
    # Wall-clock creation time so load_state()'s TTL prune stays aligned with
    # real age; handlers still evaluate expiry against their injected ``now``.
    entry = make_callback_token(
        task_id, chat_id=chat_id, user_id=user_id, created_at=datetime.now(tz=UTC)
    )
    for _ in range(5):
        token = secrets.token_hex(4)
        if token not in state.tokens:
            state.tokens[token] = entry
            cap_callback_tokens(state)
            return token
    token = secrets.token_hex(4)
    state.tokens[token] = entry
    cap_callback_tokens(state)
    return token


def _buttons_for(
    task: TaskFile,
    state: BotState,
    *,
    chat_id: int,
    user_id: int | None = None,
    now: datetime | None = None,
) -> list[list[Button]]:
    token = _token_for(
        state, task.frontmatter.id, chat_id=chat_id, user_id=user_id, now=now
    )
    row: list[Button] = []
    if task.frontmatter.approval == "required":
        row.append(Button("Approve", f"a:{token}"))
        row.append(Button("Reject", f"r:{token}"))
    if task.frontmatter.status in {"blocked", "review", "done"}:
        row.append(Button("Retry", f"y:{token}"))
    if not row:
        return []
    return [row]


def _details(task: TaskFile) -> str:
    frontmatter = task.frontmatter
    if task_is_confidential(task):
        return (
            "Confidential task on this machine.\n"
            f"Type: {frontmatter.type}. Status: {frontmatter.status}. "
            f"Approval: {frontmatter.approval}."
        )
    return (
        f"{frontmatter.title}\n"
        f"id: {frontmatter.id}\n"
        f"type: {frontmatter.type} · status: {frontmatter.status} · "
        f"approval: {frontmatter.approval}"
    )


def _card(
    task: TaskFile,
    lead: str,
    state: BotState,
    *,
    chat_id: int,
    user_id: int | None = None,
    now: datetime | None = None,
) -> Outgoing:
    if task_is_confidential(task):
        text = _details(task)
    else:
        text = f"{lead}\n{_details(task)}" if lead else _details(task)
    return Outgoing(
        text=text,
        buttons=_buttons_for(task, state, chat_id=chat_id, user_id=user_id, now=now),
        urgent=True,
    )


def _help() -> Outgoing:
    return Outgoing(HELP, urgent=True)


def _find(task_id: str) -> TaskFile | None:
    return find_task_by_id(task_id)


def _create(
    text: str,
    state: BotState,
    *,
    chat_id: int,
    user_id: int,
    now: datetime,
) -> Outgoing:
    cleaned = text.strip()
    if not cleaned:
        return Outgoing("Send the task text after /new.", urgent=True)
    task = create_task_from_text(cleaned)
    task.body = task.body.rstrip() + "\n\n---\nSource: telegram\n"
    write_task_file(task.path, task.frontmatter, task.body)
    task = find_task_by_id(task.frontmatter.id) or task
    if task_is_confidential(task):
        lead = "Saved a confidential task on this machine."
        return Outgoing(
            text=f"{lead}\n{_details(task)}",
            buttons=_buttons_for(
                task, state, chat_id=chat_id, user_id=user_id, now=now
            ),
            urgent=True,
        )
    return _card(task, "Queued.", state, chat_id=chat_id, user_id=user_id, now=now)


def _list(
    state: BotState, *, chat_id: int, user_id: int, now: datetime
) -> list[Outgoing]:
    tasks = list_work_tasks()
    if not tasks:
        return [Outgoing("No tasks in work/.", urgent=True)]
    messages = []
    for task in tasks[:_LIST_LIMIT]:
        messages.append(
            _card(task, "", state, chat_id=chat_id, user_id=user_id, now=now)
        )
    extra = len(tasks) - _LIST_LIMIT
    if extra > 0:
        messages.append(
            Outgoing(f"{extra} more. Use the CLI for the full list.", urgent=True)
        )
    return messages


def briefing_text() -> str:
    from ..runlogs import list_run_logs
    from ..status import summarize_by_status

    tasks = list_work_tasks()
    counts = summarize_by_status(tasks)
    needs_approval = [
        task
        for task in tasks
        if task.frontmatter.approval == "required"
        and task.frontmatter.status == "queued"
    ]
    blocked = [task for task in tasks if task.frontmatter.status == "blocked"]
    review = [task for task in tasks if task.frontmatter.status == "review"]
    lines = [
        f"Daily briefing. {len(tasks)} task(s) in work/.",
        f"Queued: {counts.get('queued', 0)}",
        f"In review: {len(review)}",
        f"Blocked: {len(blocked)}",
        f"Need approval: {len(needs_approval)}",
    ]
    try:
        logs = list_run_logs()
    except OSError:
        logs = []
    if logs:
        cost = sum(log.cost_usd for log in logs[:50])
        lines.append(f"Recent run cost (up to 50 logs): ${cost:.4f}")
    if needs_approval:
        lines.append("Awaiting approval:")
        for task in needs_approval[:10]:
            lines.append("• " + _brief_line(task))
    if blocked:
        lines.append("Blocked:")
        for task in blocked[:10]:
            lines.append("• " + _brief_line(task))
    from ..notify import failure_line

    alert_problem = failure_line()
    if alert_problem:
        lines.append(alert_problem)
    lines.extend(briefing_lines(limit=5))
    return "\n".join(lines)


def _brief_line(task: TaskFile) -> str:
    if task_is_confidential(task):
        frontmatter = task.frontmatter
        return (
            f"Confidential task ({frontmatter.type}, {frontmatter.status}, "
            f"approval {frontmatter.approval})"
        )
    return f"{task.frontmatter.id} — {task.frontmatter.title[:80]}"


def _show(
    task_id: str,
    state: BotState,
    *,
    chat_id: int,
    user_id: int,
    now: datetime,
) -> Outgoing:
    task = _find(task_id)
    if task is None:
        return Outgoing("No task with that id.", urgent=True)
    return _card(task, "", state, chat_id=chat_id, user_id=user_id, now=now)


def _clear_pending(state: BotState, task_id: str) -> None:
    state.pending.pop(_pending_key(task_id), None)


def _ensure_pending(
    state: BotState,
    key: str,
    now: datetime,
    fingerprint: str,
    *,
    user_id: int,
) -> None:
    """Create or keep a pending record. Does not extend a live deadline."""
    existing = state.pending.get(key)
    if (
        existing
        and existing.action == "approve"
        and pending_is_current(existing, now)
        and existing.fingerprint == fingerprint
        and pending_owned_by(existing, user_id)
    ):
        return
    state.pending[key] = PendingConfirm(
        action="approve",
        until=(now + CONFIRM_TTL).isoformat(),
        fingerprint=fingerprint,
        user_id=user_id,
    )


def _pending_still_valid(task: TaskFile) -> bool:
    """True only while the high-risk double-confirm still applies.

    If the task was approved, rejected, completed, or is no longer high-risk,
    a leftover pending record must not change it.
    """
    return (
        task.frontmatter.approval == "required"
        and task.frontmatter.status == "queued"
        and is_high_risk(task)
    )


def _confirm_buttons(
    state: BotState,
    task_id: str,
    *,
    chat_id: int,
    user_id: int,
    now: datetime,
) -> list[list[Button]]:
    token = _token_for(state, task_id, chat_id=chat_id, user_id=user_id, now=now)
    return [
        [
            Button("Confirm", f"c:{token}"),
            Button("Cancel", f"x:{token}"),
        ]
    ]


def _try_confirm(
    task: TaskFile,
    state: BotState,
    now: datetime,
    *,
    missing_prompt: str,
    actor: str,
    user_id: int,
    chat_id: int,
) -> Outgoing | None:
    """Handle a Confirm attempt. Returns a reply, or None when Approve is needed."""
    key = _pending_key(task.frontmatter.id)
    pending = state.pending.get(key)
    if pending is None or pending.action != "approve":
        return Outgoing(missing_prompt, urgent=True)
    # Another user's pending Confirm must not be cleared or used.
    if not pending_owned_by(pending, user_id):
        return Outgoing("That button expired. Send /tasks.", urgent=True)
    if not pending_is_current(pending, now):
        _clear_pending(state, task.frontmatter.id)
        return Outgoing(missing_prompt, urgent=True)
    if pending.fingerprint != task_fingerprint(task):
        _clear_pending(state, task.frontmatter.id)
        return Outgoing(
            "The task changed. Approve again. The task is unchanged.",
            urgent=True,
        )
    if not _pending_still_valid(task):
        _clear_pending(state, task.frontmatter.id)
        return Outgoing(
            "Nothing to confirm. The task is unchanged.",
            urgent=True,
        )
    _clear_pending(state, task.frontmatter.id)
    return _commit_approve(
        task, state, actor=actor, chat_id=chat_id, user_id=user_id, now=now
    )


def _start_high_risk_confirm(
    task: TaskFile,
    state: BotState,
    now: datetime,
    prompt: str,
    *,
    chat_id: int,
    user_id: int,
) -> Outgoing:
    key = _pending_key(task.frontmatter.id)
    if not _pending_still_valid(task):
        _clear_pending(state, task.frontmatter.id)
        if task.frontmatter.approval == "auto":
            return _card(
                task,
                "Policy already allows this task to run.",
                state,
                chat_id=chat_id,
                user_id=user_id,
                now=now,
            )
        return Outgoing(
            "Nothing to confirm. The task is unchanged.",
            urgent=True,
        )
    _ensure_pending(state, key, now, task_fingerprint(task), user_id=user_id)
    return Outgoing(
        prompt,
        buttons=_confirm_buttons(
            state, task.frontmatter.id, chat_id=chat_id, user_id=user_id, now=now
        ),
        urgent=True,
    )


def _approve(
    task_id: str,
    confirm: bool,
    state: BotState,
    now: datetime,
    *,
    actor: str,
    chat_id: int,
    user_id: int,
) -> Outgoing:
    task = _find(task_id)
    if task is None:
        return Outgoing("No task with that id.", urgent=True)
    if task.frontmatter.approval == "auto" and not is_high_risk(task):
        return _card(
            task,
            "Policy already allows this task to run.",
            state,
            chat_id=chat_id,
            user_id=user_id,
            now=now,
        )
    if is_high_risk(task):
        if confirm:
            reply = _try_confirm(
                task,
                state,
                now,
                missing_prompt=(
                    "Nothing to confirm. Approve first. The task is unchanged."
                ),
                actor=actor,
                user_id=user_id,
                chat_id=chat_id,
            )
            assert reply is not None
            return reply
        return _start_high_risk_confirm(
            task,
            state,
            now,
            "High-risk approval. Send the same command again with "
            "'confirm', or tap Confirm. The task is unchanged.",
            chat_id=chat_id,
            user_id=user_id,
        )
    return _commit_approve(
        task, state, actor=actor, chat_id=chat_id, user_id=user_id, now=now
    )


def _commit_approve(
    task: TaskFile,
    state: BotState,
    *,
    actor: str,
    chat_id: int,
    user_id: int,
    now: datetime,
) -> Outgoing:
    _clear_pending(state, task.frontmatter.id)
    updated = approve_task(task.frontmatter.id, actor=actor, channel="telegram")
    if updated is None:
        return Outgoing("No task with that id.", urgent=True)
    if task_is_confidential(updated):
        text = (
            "Approval recorded for a confidential task. "
            "It stays on this machine until the daemon or the CLI runs it."
        )
        return Outgoing(
            text,
            buttons=_buttons_for(
                updated, state, chat_id=chat_id, user_id=user_id, now=now
            ),
            urgent=True,
        )
    reason = task_blocked_by_policy(updated, list_work_tasks())
    text = f"Approved {updated.frontmatter.id}. Status: {updated.frontmatter.status}."
    if reason:
        text += f"\nStill blocked: {reason}"
    return Outgoing(
        text,
        buttons=_buttons_for(updated, state, chat_id=chat_id, user_id=user_id, now=now),
        urgent=True,
    )


def _reject(
    task_id: str,
    reason: str,
    state: BotState,
    *,
    actor: str,
    chat_id: int,
    user_id: int,
    now: datetime,
) -> Outgoing:
    task = _find(task_id)
    if task is None:
        return Outgoing("No task with that id.", urgent=True)
    _clear_pending(state, task_id)
    note = reason.strip() or "Rejected from Telegram"
    updated = reject_task(task.frontmatter.id, note, actor=actor, channel="telegram")
    if updated is None:
        return Outgoing("No task with that id.", urgent=True)
    if task_is_confidential(updated):
        return Outgoing(
            "Rejected a confidential task. Status: blocked.",
            buttons=_buttons_for(
                updated, state, chat_id=chat_id, user_id=user_id, now=now
            ),
            urgent=True,
        )
    return _card(updated, "Rejected.", state, chat_id=chat_id, user_id=user_id, now=now)


def _retry(
    task_id: str,
    state: BotState,
    *,
    chat_id: int,
    user_id: int,
    now: datetime,
) -> Outgoing:
    task = _find(task_id)
    if task is None:
        return Outgoing("No task with that id.", urgent=True)
    _clear_pending(state, task_id)
    updated, error = reopen_task(task.frontmatter.id)
    if updated is None:
        return Outgoing("No task with that id.", urgent=True)
    confidential = task_is_confidential(updated)
    if error:
        if confidential:
            return Outgoing(
                "This confidential task could not be retried. Check it on this machine.",
                urgent=True,
            )
        return Outgoing(f"Could not retry. {error}", urgent=True)
    if confidential:
        return Outgoing(
            "Confidential task queued again.",
            buttons=_buttons_for(
                updated, state, chat_id=chat_id, user_id=user_id, now=now
            ),
            urgent=True,
        )
    return _card(
        updated, "Queued again.", state, chat_id=chat_id, user_id=user_id, now=now
    )


def _dispatch(
    intent: Intent,
    state: BotState,
    now: datetime,
    *,
    actor: str,
    chat_id: int,
    user_id: int,
) -> list[Outgoing]:
    if intent.kind == "help":
        return [_help()]
    if intent.kind == "new":
        return [_create(intent.text, state, chat_id=chat_id, user_id=user_id, now=now)]
    if intent.kind == "list":
        return _list(state, chat_id=chat_id, user_id=user_id, now=now)
    if intent.kind == "briefing":
        return [Outgoing(briefing_text(), urgent=True)]
    if intent.kind == "show":
        return [_show(intent.task_id, state, chat_id=chat_id, user_id=user_id, now=now)]
    if intent.kind == "approve":
        return [
            _approve(
                intent.task_id,
                intent.confirm,
                state,
                now,
                actor=actor,
                chat_id=chat_id,
                user_id=user_id,
            )
        ]
    if intent.kind == "reject":
        return [
            _reject(
                intent.task_id,
                intent.reason,
                state,
                actor=actor,
                chat_id=chat_id,
                user_id=user_id,
                now=now,
            )
        ]
    if intent.kind == "retry":
        return [
            _retry(intent.task_id, state, chat_id=chat_id, user_id=user_id, now=now)
        ]
    return [_help()]


def handle_text(
    *,
    user_id: int,
    chat_id: int,
    text: str,
    chat_type: str = "private",
    now: datetime | None = None,
    model_output: str | None = None,
) -> list[Outgoing]:
    if not gate(user_id, chat_id, chat_type, "message"):
        return []
    moment = _now(now)
    try:
        settings = load_settings()
    except (ValueError, OSError):
        log_event("settings error")
        return []
    intent = parse_intent(text)
    if intent.kind == "unknown":
        if settings.model_fallback and model_output:
            parsed = intent_from_model(model_output)
            if parsed is None:
                intent = Intent("help")
            else:
                if parsed.kind == "new" and not parsed.text.strip():
                    parsed.text = text
                parsed.confirm = False
                intent = parsed
        else:
            intent = Intent("help")
    state = load_state()
    prune_expired_pending(state, moment)
    prune_expired_tokens(state, moment)
    replies = _dispatch(
        intent,
        state,
        moment,
        actor=telegram_actor(user_id),
        chat_id=chat_id,
        user_id=user_id,
    )
    save_state(state)
    return [_guard(reply, settings) for reply in replies]


_EXPIRED_BUTTON = "That button expired. Send /tasks."


def handle_callback(
    *,
    user_id: int,
    chat_id: int,
    data: str,
    chat_type: str = "private",
    now: datetime | None = None,
) -> list[Outgoing]:
    if not gate(user_id, chat_id, chat_type, "callback"):
        return []
    moment = _now(now)
    settings = load_settings()
    match = _CALLBACK.match(data or "")
    if not match:
        return [_guard(Outgoing("That button is not valid.", urgent=True), settings)]
    action, token = match.group(1), match.group(2)
    state = load_state()
    prune_expired_pending(state, moment)
    prune_expired_tokens(state, moment)
    entry: CallbackToken | None = state.tokens.get(token)
    actor = telegram_actor(user_id)
    if entry is None:
        save_state(state)
        return [_guard(Outgoing(_EXPIRED_BUTTON, urgent=True), settings)]
    # Wrong chat/user: fail closed without mutating the rightful owner's token.
    if not callback_token_matches(entry, chat_id=chat_id, user_id=user_id):
        save_state(state)
        return [_guard(Outgoing(_EXPIRED_BUTTON, urgent=True), settings)]
    if callback_token_expired(entry, moment):
        del state.tokens[token]
        save_state(state)
        return [_guard(Outgoing(_EXPIRED_BUTTON, urgent=True), settings)]
    task_id = entry.task_id
    task = _find(task_id)
    if task is None:
        save_state(state)
        return [
            _guard(Outgoing("That task is no longer in work/.", urgent=True), settings)
        ]

    if action == "x":
        key = _pending_key(task_id)
        pending = state.pending.get(key)
        if (
            pending is not None
            and pending.action == "approve"
            and not pending_owned_by(pending, user_id)
        ):
            # Do not clear another user's pending Confirm.
            save_state(state)
            return [_guard(Outgoing(_EXPIRED_BUTTON, urgent=True), settings)]
        had_current = (
            pending is not None
            and pending.action == "approve"
            and pending_is_current(pending, moment)
            and pending_owned_by(pending, user_id)
        )
        _clear_pending(state, task_id)
        save_state(state)
        if had_current:
            message = "Approval cancelled. The task is unchanged."
        else:
            message = "Nothing to cancel. The task is unchanged."
        return [_guard(Outgoing(message, urgent=True), settings)]

    if action == "a":
        reply = _callback_approve(
            task,
            state,
            moment,
            confirmed=False,
            actor=actor,
            chat_id=chat_id,
            user_id=user_id,
        )
    elif action == "c":
        reply = _callback_approve(
            task,
            state,
            moment,
            confirmed=True,
            actor=actor,
            chat_id=chat_id,
            user_id=user_id,
        )
    elif action == "r":
        reply = _reject(
            task_id,
            "",
            state,
            actor=actor,
            chat_id=chat_id,
            user_id=user_id,
            now=moment,
        )
    elif action == "y":
        reply = _retry(task_id, state, chat_id=chat_id, user_id=user_id, now=moment)
    else:
        reply = Outgoing("That button is not valid.", urgent=True)
    save_state(state)
    return [_guard(reply, settings)]


def _callback_approve(
    task: TaskFile,
    state: BotState,
    now: datetime,
    *,
    confirmed: bool,
    actor: str,
    chat_id: int,
    user_id: int,
) -> Outgoing:
    if task.frontmatter.approval == "auto" and not is_high_risk(task):
        return _card(
            task,
            "Policy already allows this task to run.",
            state,
            chat_id=chat_id,
            user_id=user_id,
            now=now,
        )
    if is_high_risk(task):
        if confirmed:
            reply = _try_confirm(
                task,
                state,
                now,
                missing_prompt=(
                    "Nothing to confirm. Tap Approve first. The task is unchanged."
                ),
                actor=actor,
                user_id=user_id,
                chat_id=chat_id,
            )
            assert reply is not None
            return reply
        return _start_high_risk_confirm(
            task,
            state,
            now,
            "High-risk approval. Tap Confirm to approve. The task is unchanged.",
            chat_id=chat_id,
            user_id=user_id,
        )
    # Normal (non-high-risk) tasks approve on the first Approve tap. A lone
    # Confirm with no pending high-risk step is a safe no-op.
    if confirmed:
        return Outgoing(
            "Nothing to confirm. The task is unchanged.",
            urgent=True,
        )
    return _commit_approve(
        task, state, actor=actor, chat_id=chat_id, user_id=user_id, now=now
    )


def hold_outgoing(
    chat_id: int, outgoing: Outgoing, now: datetime | None = None
) -> bool:
    """Park a non-urgent message during quiet hours. Returns True if held."""
    moment = _now(now)
    settings = load_settings()
    if should_deliver(outgoing.urgent, moment, settings):
        return False
    state = load_state()
    state.held.append(
        HeldMessage(
            chat_id=chat_id,
            text=outgoing.text,
            buttons=[
                [
                    {"text": button.text, "callback_data": button.callback_data}
                    for button in row
                ]
                for row in outgoing.buttons
            ],
        )
    )
    save_state(state)
    return True


def scheduled_messages(now: datetime | None = None) -> list[ScheduledMessage]:
    """Briefing and any held non-urgent messages. Empty during quiet hours.

    This only reads. Nothing is cleared or marked until ``settle_scheduled``
    reports what was actually delivered, so a failed send is retried.
    """
    moment = _now(now)
    settings = load_settings()
    if in_quiet_hours(moment, settings):
        return []
    state = load_state()
    outgoing: list[ScheduledMessage] = []
    for item in state.held:
        outgoing.append(
            ScheduledMessage(
                chat_id=item.chat_id,
                text=item.text,
                buttons=item.buttons,
                kind="held",
                held_id=item.id,
            )
        )
    if briefing_due(moment, settings, state.last_briefing_date):
        text = redact_text(briefing_text(), settings=settings)
        for chat_id in target_chat_ids(settings):
            # Briefing has no inline buttons.
            outgoing.append(
                ScheduledMessage(chat_id=chat_id, text=_clip(text), kind="briefing")
            )
    return outgoing


def settle_scheduled(
    results: list[tuple[ScheduledMessage, bool]], now: datetime | None = None
) -> None:
    """Record which scheduled messages were delivered.

    A delivered held message is removed. A failed one stays for the next tick
    and, after MAX_HELD_ATTEMPTS, is dropped and reported as a notifier failure.
    The briefing counts as sent for the day once any chat received it.
    """
    from .. import notify

    if not results:
        return
    moment = _now(now)
    settings = load_settings()
    state = load_state()
    done = {m.held_id for m, ok in results if m.kind == "held" and ok}
    failed = {m.held_id for m, ok in results if m.kind == "held" and not ok}
    kept: list[HeldMessage] = []
    for item in state.held:
        if item.id in done:
            continue
        if item.id in failed:
            item.attempts += 1
            if item.attempts >= MAX_HELD_ATTEMPTS:
                log_event(f"held message dropped after {item.attempts} attempts")
                notify.record_event(
                    kind=notify.KIND_NOTIFIER_FAILED,
                    detail=(
                        "A held Telegram message could not be delivered after "
                        f"{item.attempts} attempts and was dropped."
                    ),
                    dedup_key=f"{notify.KIND_NOTIFIER_FAILED}:held:{item.id}",
                    now=moment,
                )
                continue
        kept.append(item)
    state.held = kept
    if any(m.kind == "briefing" and ok for m, ok in results):
        state.last_briefing_date = local_date(moment, settings)
    save_state(state)
