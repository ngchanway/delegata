"""Durable notification outbox for failures and waiting approvals (#11).

The daemon and the run loop only *record* events here. They never send anything
and never read a credential. The Telegram bot drains the outbox from its own
60-second tick (``delegata/telegram/alerts.py``), so an alert survives a bot
restart and a failed send is retried, then parked on a visible dead list.

Storage is one JSON file, ``$DELEGATA_HOME/notifications/outbox.json``, guarded by
a lock file so the daemon, the CLI and the bot can write it safely. It holds:

* ``events``: pending and recently finished events,
* ``dead``: events that could not be delivered (kept so ``doctor`` can show them),
* ``approvals``: per-episode tracking for queued ``approval: required`` tasks
  (``first_seen``, whether a reminder was sent), so the task file format needs
  no new field. Reminder and timeout durations come from ``policies/rules.yaml``,
* ``last_failure``: the most recent delivery failure (error type only).

Delivery is at-least-once: a crash between a send and its bookkeeping can repeat
one alert. Nothing here ever raises into a run: a recording failure is reported
on stderr and the run carries on.
"""

from __future__ import annotations

import contextlib
import datetime
import hashlib
import json
import os
import re
import secrets
import sys
from collections.abc import Iterator
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from .paths import PATHS
from .types import TaskFile

KIND_RUN_FAILED = "run_failed"
KIND_APPROVAL_WAITING = "approval_waiting"
KIND_APPROVAL_REMINDER = "approval_reminder"
KIND_APPROVAL_TIMEOUT = "approval_timeout"
KIND_NOTIFIER_FAILED = "notifier_failed"
KIND_DAILY_SPEND_CAP = "daily_spend_cap"
KINDS = (
    KIND_RUN_FAILED,
    KIND_APPROVAL_WAITING,
    KIND_APPROVAL_REMINDER,
    KIND_APPROVAL_TIMEOUT,
    KIND_NOTIFIER_FAILED,
    KIND_DAILY_SPEND_CAP,
)
# Alerts that still need Approve/Reject while the task is queued + required.
APPROVAL_ACTIONABLE_KINDS = frozenset({KIND_APPROVAL_WAITING, KIND_APPROVAL_REMINDER})

STATUS_PENDING = "pending"
STATUS_SENT = "sent"
STATUS_SKIPPED = "skipped"
STATUS_DEAD = "dead"

MAX_ATTEMPTS = 5
# Wait after the 1st, 2nd and 3rd failed attempt; later attempts reuse the last.
BACKOFF_SECONDS = (60, 300, 1800)
SETUP_DEDUP_WINDOW = datetime.timedelta(hours=6)
EXPIRE_PENDING_AFTER = datetime.timedelta(days=7)
KEEP_FINISHED_FOR = datetime.timedelta(days=14)
KEEP_DEAD_FOR = datetime.timedelta(days=30)
# Dead alerts older than this stop counting in doctor and the briefing.
DEAD_VISIBLE_FOR = datetime.timedelta(days=7)
# A corrupt-outbox backup this recent is still reported by doctor and briefings.
CORRUPT_VISIBLE_FOR = DEAD_VISIBLE_FOR
# Pending longer than this means the bot is not draining the outbox.
STALE_PENDING_AFTER = datetime.timedelta(minutes=15)
MAX_DEAD = 200
TITLE_LIMIT = 80
DETAIL_LIMIT = 200


@dataclass
class Event:
    id: str
    kind: str
    task_id: str
    title: str
    detail: str
    dedup_key: str
    created: str
    attempts: int = 0
    next_attempt: str = ""
    status: str = STATUS_PENDING
    last_error_type: str = ""
    delivered_to: list[int] = field(default_factory=list)
    sent_at: str = ""
    confidential: bool = False
    note: str = ""


@dataclass
class ApprovalEpisode:
    """One stretch of waiting for approval on a task (outbox-only state)."""

    first_seen: str
    reminded: bool = False

    def as_dict(self) -> dict[str, str | bool]:
        return {"first_seen": self.first_seen, "reminded": self.reminded}


@dataclass
class Outbox:
    events: list[Event] = field(default_factory=list)
    dead: list[Event] = field(default_factory=list)
    approvals: dict[str, ApprovalEpisode] = field(default_factory=dict)
    last_failure: dict[str, str] = field(default_factory=dict)


@dataclass
class Summary:
    pending: int = 0
    stale_pending: int = 0
    dead: int = 0
    oldest_pending: str = ""
    last_error_type: str = ""
    last_failure_at: str = ""
    # outbox.json exists but cannot be read right now.
    outbox_corrupt: bool = False
    # Name of a corrupt-outbox backup from the last CORRUPT_VISIBLE_FOR, if any.
    corrupt_backup: str = ""


# --- time helpers ---------------------------------------------------------


def _now(moment: datetime.datetime | None) -> datetime.datetime:
    if moment is None:
        return datetime.datetime.now(tz=datetime.UTC)
    if moment.tzinfo is None:
        return moment.replace(tzinfo=datetime.UTC)
    return moment


def _stamp(moment: datetime.datetime) -> str:
    return moment.astimezone(datetime.UTC).isoformat(timespec="seconds")


def _parse(value: str) -> datetime.datetime | None:
    try:
        parsed = datetime.datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=datetime.UTC)


# --- scrubbing ------------------------------------------------------------

_REDACTED = "[redacted]"
_SCRUBBERS: tuple[tuple[re.Pattern[str], str], ...] = (
    # user:password@ inside any URL
    (re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://)[^\s/@]+@"), rf"\1{_REDACTED}@"),
    # Authorization: Bearer xxx / Basic xxx
    (
        re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]{8,}"),
        rf"\1 {_REDACTED}",
    ),
    # name=value or name: value for secret-looking names
    (
        re.compile(
            r"(?i)\b(api[_-]?key|x-api-key|access[_-]?token|auth[_-]?token|token"
            r"|secret|password|passwd|authorization)\b(\s*[:=]\s*)[\"']?[^\s\"',;]+"
        ),
        rf"\1\2{_REDACTED}",
    ),
    # well-known key shapes
    (
        re.compile(
            r"\b(?:sk-[A-Za-z0-9_-]{8,}|AIza[0-9A-Za-z_-]{20,}|gh[pousr]_[A-Za-z0-9]{20,}"
            r"|github_pat_[A-Za-z0-9_]{20,}|xox[abprs]-[A-Za-z0-9-]{10,}|AKIA[0-9A-Z]{16}"
            r"|\d{6,}:[A-Za-z0-9_-]{30,}|eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"
            r"\.[A-Za-z0-9_-]{8,})"
        ),
        _REDACTED,
    ),
    # long unbroken mixed letter/digit strings look like keys
    (
        re.compile(
            r"\b(?=[A-Za-z0-9_]*\d)(?=[A-Za-z0-9_]*[A-Za-z])[A-Za-z0-9_]{32,}\b"
        ),
        _REDACTED,
    ),
)


def scrub(text: str) -> str:
    """Remove key-like strings, bearer/basic values and URL credentials."""
    cleaned = text
    for pattern, replacement in _SCRUBBERS:
        cleaned = pattern.sub(replacement, cleaned)
    return cleaned


def one_line(text: str | None, limit: int = DETAIL_LIMIT) -> str:
    """First non-empty line, scrubbed and truncated."""
    for line in (text or "").splitlines():
        stripped = line.strip()
        if stripped:
            cleaned = scrub(stripped)
            if len(cleaned) > limit:
                return cleaned[: limit - 1].rstrip() + "…"
            return cleaned
    return ""


# --- storage --------------------------------------------------------------


def outbox_dir() -> Path:
    return PATHS.home / "notifications"


def outbox_path() -> Path:
    return outbox_dir() / "outbox.json"


def _event_from(raw: object) -> Event | None:
    if not isinstance(raw, dict):
        return None
    data: dict[str, Any] = raw
    try:
        delivered = [int(c) for c in data.get("delivered_to") or []]
        return Event(
            id=str(data["id"]),
            kind=str(data["kind"]),
            task_id=str(data.get("task_id") or ""),
            title=str(data.get("title") or ""),
            detail=str(data.get("detail") or ""),
            dedup_key=str(data.get("dedup_key") or ""),
            created=str(data.get("created") or ""),
            attempts=int(data.get("attempts") or 0),
            next_attempt=str(data.get("next_attempt") or ""),
            status=str(data.get("status") or STATUS_PENDING),
            last_error_type=str(data.get("last_error_type") or ""),
            delivered_to=delivered,
            sent_at=str(data.get("sent_at") or ""),
            confidential=bool(data.get("confidential")),
            note=str(data.get("note") or ""),
        )
    except (KeyError, TypeError, ValueError):
        return None


def _from_json(loaded: object) -> Outbox:
    box = Outbox()
    if not isinstance(loaded, dict):
        raise ValueError("outbox is not a JSON object")
    data: dict[str, Any] = loaded
    for raw in data.get("events") or []:
        event = _event_from(raw)
        if event is not None:
            box.events.append(event)
    for raw in data.get("dead") or []:
        event = _event_from(raw)
        if event is not None:
            box.dead.append(event)
    approvals = data.get("approvals") or {}
    if isinstance(approvals, dict):
        for key, raw in approvals.items():
            episode = _approval_from(raw)
            if episode is not None:
                box.approvals[str(key)] = episode
    failure = data.get("last_failure") or {}
    if isinstance(failure, dict):
        box.last_failure = {str(k): str(v) for k, v in failure.items()}
    return box


def _approval_from(raw: object) -> ApprovalEpisode | None:
    """Read an approval episode. Legacy values were a bare ``first_seen`` string."""
    if isinstance(raw, str) and raw:
        return ApprovalEpisode(first_seen=raw)
    if isinstance(raw, dict):
        first_seen = raw.get("first_seen")
        if isinstance(first_seen, str) and first_seen:
            return ApprovalEpisode(
                first_seen=first_seen, reminded=bool(raw.get("reminded"))
            )
    return None


def _read(path: Path) -> tuple[Outbox, bool]:
    """Outbox from disk. The flag is True when the file exists but is unreadable."""
    if not path.is_file():
        return Outbox(), False
    try:
        return _from_json(json.loads(path.read_text(encoding="utf-8"))), False
    except (OSError, ValueError):
        return Outbox(), True


def _write(path: Path, box: Outbox) -> None:
    payload = {
        "version": 1,
        "events": [asdict(e) for e in box.events],
        "dead": [asdict(e) for e in box.dead],
        "approvals": {k: v.as_dict() for k, v in box.approvals.items()},
        "last_failure": box.last_failure,
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    os.replace(temporary, path)


@contextlib.contextmanager
def _locked(directory: Path) -> Iterator[None]:
    directory.mkdir(parents=True, exist_ok=True)
    if sys.platform == "win32":
        yield
        return
    import fcntl

    with (directory / "outbox.lock").open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


@contextlib.contextmanager
def _transaction(now: datetime.datetime) -> Iterator[Outbox]:
    """Locked read-modify-write. Nothing is saved if the body raises."""
    path = outbox_path()
    with _locked(path.parent):
        box, corrupt = _read(path)
        if corrupt:
            # Copy, don't move: if the write below fails, the unreadable file is
            # still in place and summarize() keeps reporting it.
            _back_up_corrupt(path, now)
            box.last_failure = {
                "at": _stamp(now),
                "error_type": "OutboxCorrupt",
                "kind": "outbox",
                "event_id": "",
            }
        yield box
        _prune(box, now)
        _write(path, box)


CORRUPT_PREFIX = "outbox.corrupt-"


def _back_up_corrupt(path: Path, now: datetime.datetime) -> Path | None:
    """Copy an unreadable outbox aside for inspection. Never raises.

    A retried transaction on the same corrupt file reuses an identical backup
    instead of writing another one.
    """
    try:
        data = path.read_bytes()
        for existing in path.parent.glob(f"{CORRUPT_PREFIX}*"):
            with contextlib.suppress(OSError):
                if existing.read_bytes() == data:
                    return existing
        backup = path.with_name(f"{CORRUPT_PREFIX}{int(now.timestamp())}")
        suffix = 0
        while backup.exists():
            suffix += 1
            backup = path.with_name(f"{CORRUPT_PREFIX}{int(now.timestamp())}-{suffix}")
        backup.write_bytes(data)
        return backup
    except OSError:
        return None


def _backup_time(backup: Path) -> datetime.datetime | None:
    """When a backup was made: the timestamp in its name, else its mtime."""
    stamp = backup.name.removeprefix(CORRUPT_PREFIX).split("-", 1)[0]
    try:
        return datetime.datetime.fromtimestamp(int(stamp), tz=datetime.UTC)
    except (ValueError, OverflowError, OSError):
        pass
    try:
        return datetime.datetime.fromtimestamp(backup.stat().st_mtime, tz=datetime.UTC)
    except OSError:
        return None


def recent_corrupt_backup(now: datetime.datetime | None = None) -> Path | None:
    """Newest outbox.corrupt-* backup made within CORRUPT_VISIBLE_FOR, if any."""
    moment = _now(now)
    newest: tuple[datetime.datetime, Path] | None = None
    try:
        backups = list(outbox_dir().glob(f"{CORRUPT_PREFIX}*"))
    except OSError:
        return None
    for backup in backups:
        made = _backup_time(backup)
        if made is None or moment - made > CORRUPT_VISIBLE_FOR:
            continue
        if newest is None or made > newest[0]:
            newest = (made, backup)
    return newest[1] if newest else None


def _prune(box: Outbox, now: datetime.datetime) -> None:
    def age(event: Event) -> datetime.timedelta:
        created = _parse(event.sent_at or event.created)
        return now - created if created else datetime.timedelta(0)

    box.events = [
        e
        for e in box.events
        if e.status == STATUS_PENDING or age(e) <= KEEP_FINISHED_FOR
    ]
    box.dead = [e for e in box.dead if age(e) <= KEEP_DEAD_FOR][-MAX_DEAD:]


def _internal_error(where: str, exc: BaseException) -> None:
    print(f"[notify] could not {where}: {type(exc).__name__}", file=sys.stderr)


# --- recording ------------------------------------------------------------


def _is_duplicate(
    box: Outbox, key: str, window: datetime.timedelta | None, now: datetime.datetime
) -> bool:
    for event in (*box.events, *box.dead):
        if event.dedup_key != key:
            continue
        if window is None:
            return True
        created = _parse(event.created)
        if created is not None and now - created < window:
            return True
    return False


def _add_event(
    box: Outbox,
    *,
    kind: str,
    task_id: str,
    title: str,
    detail: str,
    dedup_key: str,
    window: datetime.timedelta | None,
    confidential: bool,
    now: datetime.datetime,
) -> Event | None:
    if _is_duplicate(box, dedup_key, window, now):
        return None
    event = Event(
        id=secrets.token_hex(6),
        kind=kind,
        task_id=task_id,
        title=title,
        detail=detail,
        dedup_key=dedup_key,
        created=_stamp(now),
        next_attempt=_stamp(now),
        confidential=confidential,
    )
    box.events.append(event)
    return event


def _confidential(task: TaskFile) -> bool:
    """True when the task must not be described. Fails closed on any error."""
    try:
        from .telegram.redact import task_is_confidential

        return task_is_confidential(task)
    except Exception:  # noqa: BLE001 - unknown means treat as confidential
        return True


def _short_hash(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8"), usedforsecurity=False).hexdigest()[:10]


def record_event(
    *,
    kind: str,
    detail: str,
    dedup_key: str,
    task_id: str = "",
    title: str = "",
    confidential: bool = False,
    window: datetime.timedelta | None = None,
    now: datetime.datetime | None = None,
) -> Event | None:
    """Queue any event. Text is scrubbed and cut to one line. Never raises."""
    moment = _now(now)
    try:
        with _transaction(moment) as box:
            return _add_event(
                box,
                kind=kind,
                task_id=task_id,
                title="" if confidential else one_line(title, TITLE_LIMIT),
                detail="" if confidential else one_line(detail),
                dedup_key=dedup_key,
                window=window,
                confidential=confidential,
                now=moment,
            )
    except Exception as exc:  # noqa: BLE001
        _internal_error(f"record a {kind} alert", exc)
        return None


def record_run_failed(
    task: TaskFile,
    reason: str | None,
    *,
    setup: bool = False,
    now: datetime.datetime | None = None,
) -> Event | None:
    """Queue a run_failed alert. Never raises.

    Each failed attempt is its own event (keyed on ``last_run``). A ``setup``
    failure leaves the task queued, so the daemon would hit it every cycle; those
    are keyed on the error text and repeat at most once per SETUP_DEDUP_WINDOW.
    """
    moment = _now(now)
    try:
        frontmatter = task.frontmatter
        confidential = _confidential(task)
        first_line = one_line(reason)
        if setup:
            key = f"{KIND_RUN_FAILED}:{frontmatter.id}:setup:{_short_hash(first_line)}"
            window: datetime.timedelta | None = SETUP_DEDUP_WINDOW
        else:
            attempt = frontmatter.last_run or _stamp(moment)
            key = f"{KIND_RUN_FAILED}:{frontmatter.id}:{attempt}"
            window = None
        with _transaction(moment) as box:
            return _add_event(
                box,
                kind=KIND_RUN_FAILED,
                task_id=frontmatter.id,
                title="" if confidential else one_line(frontmatter.title, TITLE_LIMIT),
                detail="" if confidential else first_line,
                dedup_key=key,
                window=window,
                confidential=confidential,
                now=moment,
            )
    except Exception as exc:  # noqa: BLE001 - an alert must never break a run
        _internal_error("record a run_failed alert", exc)
        return None


def _format_hours(hours: float) -> str:
    return f"{hours:g}"


def _apply_stay_blocked(task: TaskFile, *, hours: float) -> bool:
    """Fail-closed timeout: block the task, keep ``approval: required`` + ``gated``.

    Returns False if the task file could not be updated.
    """
    from .markdown import write_task_file
    from .tasks import find_task_by_id

    try:
        live = find_task_by_id(task.frontmatter.id) or task
        frontmatter = live.frontmatter
        frontmatter.status = "blocked"
        frontmatter.approval = "required"
        frontmatter.gated = True
        frontmatter.last_error = (
            f"Approval timed out after {_format_hours(hours)}h waiting; "
            "stays blocked until approved (timeout_fallback=stay_blocked)"
        )
        write_task_file(Path(live.path), frontmatter, live.body)
        # Keep the caller's copy in sync when it is the same episode.
        task.frontmatter.status = frontmatter.status
        task.frontmatter.approval = frontmatter.approval
        task.frontmatter.gated = frontmatter.gated
        task.frontmatter.last_error = frontmatter.last_error
        return True
    except Exception as exc:  # noqa: BLE001
        _internal_error("apply approval timeout", exc)
        return False


def scan_approvals(
    tasks: list[TaskFile] | None = None, now: datetime.datetime | None = None
) -> list[Event]:
    """Notice waiting approvals; queue waiting/reminder/timeout alerts.

    ``first_seen`` (and whether a reminder was sent) lives in the outbox, not in
    the task file. A task that is approved, timed out, or removed leaves the
    table, so waiting again starts a new episode. Reminder and timeout durations
    come from ``approval_waiting_policy()`` (defaults: 4h / 24h / stay_blocked).
    """
    moment = _now(now)
    try:
        from .policy import approval_waiting_policy

        if tasks is None:
            from .tasks import list_work_tasks

            tasks = list_work_tasks()
        waiting = {
            t.frontmatter.id: t
            for t in tasks
            if t.frontmatter.approval == "required" and t.frontmatter.status == "queued"
        }
        policy = approval_waiting_policy()
        with _transaction(moment) as box:
            for gone in set(box.approvals) - set(waiting):
                del box.approvals[gone]
            created: list[Event] = []
            for task_id, task in waiting.items():
                episode = box.approvals.get(task_id)
                confidential = _confidential(task)
                title = (
                    ""
                    if confidential
                    else one_line(task.frontmatter.title, TITLE_LIMIT)
                )
                if episode is None:
                    first_seen = _stamp(moment)
                    box.approvals[task_id] = ApprovalEpisode(first_seen=first_seen)
                    event = _add_event(
                        box,
                        kind=KIND_APPROVAL_WAITING,
                        task_id=task_id,
                        title=title,
                        detail="",
                        dedup_key=f"{KIND_APPROVAL_WAITING}:{task_id}:{first_seen}",
                        window=None,
                        confidential=confidential,
                        now=moment,
                    )
                    if event is not None:
                        created.append(event)
                    continue

                first_seen_at = _parse(episode.first_seen)
                if first_seen_at is None:
                    continue
                age = moment - first_seen_at

                # Timeout first: if both fire on the same cycle, the task blocks
                # and the reminder is moot.
                if (
                    policy.timeout_after is not None
                    and policy.timeout_hours is not None
                    and age >= policy.timeout_after
                ):
                    if not _apply_stay_blocked(task, hours=policy.timeout_hours):
                        continue
                    del box.approvals[task_id]
                    detail = (
                        ""
                        if confidential
                        else (
                            f"Timed out after {_format_hours(policy.timeout_hours)}h; "
                            "stays blocked until approved"
                        )
                    )
                    event = _add_event(
                        box,
                        kind=KIND_APPROVAL_TIMEOUT,
                        task_id=task_id,
                        title=title,
                        detail=detail,
                        dedup_key=(
                            f"{KIND_APPROVAL_TIMEOUT}:{task_id}:{episode.first_seen}"
                        ),
                        window=None,
                        confidential=confidential,
                        now=moment,
                    )
                    if event is not None:
                        created.append(event)
                    continue

                if (
                    policy.reminder_after is not None
                    and policy.reminder_hours is not None
                    and not episode.reminded
                    and age >= policy.reminder_after
                ):
                    episode.reminded = True
                    detail = (
                        ""
                        if confidential
                        else (
                            f"Still waiting after "
                            f"{_format_hours(policy.reminder_hours)}h"
                        )
                    )
                    event = _add_event(
                        box,
                        kind=KIND_APPROVAL_REMINDER,
                        task_id=task_id,
                        title=title,
                        detail=detail,
                        dedup_key=(
                            f"{KIND_APPROVAL_REMINDER}:{task_id}:{episode.first_seen}"
                        ),
                        window=None,
                        confidential=confidential,
                        now=moment,
                    )
                    if event is not None:
                        created.append(event)
            return created
    except Exception as exc:  # noqa: BLE001
        _internal_error("scan approvals", exc)
        return []


# --- delivery bookkeeping (called by the Telegram bot) --------------------


def _kill(box: Outbox, event: Event, reason: str, now: datetime.datetime) -> None:
    """Move an event to the dead list and queue a notifier_failed alert."""
    event.status = STATUS_DEAD
    event.note = reason
    box.events = [e for e in box.events if e.id != event.id]
    box.dead.append(event)
    if event.kind == KIND_NOTIFIER_FAILED:
        return  # never alert about the alert about an alert
    cause = event.last_error_type or reason
    subject = (
        "a confidential task" if event.confidential else f"{event.task_id or 'a task'}"
    )
    _add_event(
        box,
        kind=KIND_NOTIFIER_FAILED,
        task_id=event.task_id,
        title="",
        detail=(
            f"{event.kind} alert for {subject} was not delivered after "
            f"{event.attempts} attempt(s): {cause}"
        ),
        dedup_key=f"{KIND_NOTIFIER_FAILED}:{event.id}",
        window=None,
        confidential=event.confidential,
        now=now,
    )


def claim_due(now: datetime.datetime | None = None) -> list[Event]:
    """Pending events that are due. Also retires events pending for too long."""
    moment = _now(now)
    with _transaction(moment) as box:
        for event in list(box.events):
            created = _parse(event.created)
            if (
                event.status == STATUS_PENDING
                and created is not None
                and moment - created > EXPIRE_PENDING_AFTER
            ):
                _kill(box, event, "expired before delivery", moment)
        due: list[Event] = []
        for event in box.events:
            if event.status != STATUS_PENDING:
                continue
            at = _parse(event.next_attempt)
            if at is None or at <= moment:
                due.append(event)
        return [Event(**asdict(e)) for e in due]


def mark_skipped(
    event_ids: list[str], reason: str, now: datetime.datetime | None = None
) -> None:
    """Close events that no longer need sending (for example, already approved)."""
    moment = _now(now)
    if not event_ids:
        return
    with _transaction(moment) as box:
        for event in box.events:
            if event.id in event_ids and event.status == STATUS_PENDING:
                event.status = STATUS_SKIPPED
                event.note = reason
                event.sent_at = _stamp(moment)


@dataclass
class SendFailure:
    error_type: str
    retry_after: float | None = None


def record_delivery(
    *,
    delivered: dict[int, list[str]],
    failures: dict[str, SendFailure],
    targets: list[int],
    now: datetime.datetime | None = None,
) -> list[Event]:
    """Apply one tick's results. Returns events that just became dead.

    ``delivered`` maps a chat id to the event ids sent there. An event is done
    once every target chat has it. A failure with ``retry_after`` (Telegram 429)
    waits that long and does not use up an attempt; any other failure counts and
    backs off 1, 5, then 30 minutes. The fifth failed attempt makes it dead.

    Delivery is intentionally at-least-once. If the process dies after Telegram
    accepted a message but before this runs, the event is still pending and is
    sent again on the next tick. Telegram's sendMessage has no idempotency key,
    so exactly-once is not possible, and marking an event "sending" first would
    only trade that duplicate for a lost alert. A repeated alert is the safer
    failure. The bot calls this after each chat's send, so the repeat is at most
    one chat's digest.
    """
    moment = _now(now)
    died: list[Event] = []
    with _transaction(moment) as box:
        by_id = {e.id: e for e in box.events}
        for chat_id, ids in delivered.items():
            for event_id in ids:
                event = by_id.get(event_id)
                if event is not None and chat_id not in event.delivered_to:
                    event.delivered_to.append(chat_id)
        for event_id, failure in failures.items():
            event = by_id.get(event_id)
            if event is None or event.status != STATUS_PENDING:
                continue
            event.last_error_type = failure.error_type
            box.last_failure = {
                "at": _stamp(moment),
                "error_type": failure.error_type,
                "kind": event.kind,
                "event_id": event.id,
            }
            if failure.retry_after is not None:
                wait = datetime.timedelta(seconds=max(failure.retry_after, 1))
                event.next_attempt = _stamp(moment + wait)
                continue
            event.attempts += 1
            if event.attempts >= MAX_ATTEMPTS:
                _kill(box, event, "delivery failed", moment)
                died.append(event)
                continue
            index = min(event.attempts, len(BACKOFF_SECONDS)) - 1
            wait = datetime.timedelta(seconds=BACKOFF_SECONDS[index])
            event.next_attempt = _stamp(moment + wait)
        for event in list(box.events):
            if (
                event.status == STATUS_PENDING
                and event.id not in failures
                and targets
                and set(targets) <= set(event.delivered_to)
            ):
                event.status = STATUS_SENT
                event.sent_at = _stamp(moment)
    return died


def note_failure(
    error_type: str, kind: str = "bot", now: datetime.datetime | None = None
) -> None:
    """Remember a delivery problem that is not tied to one event."""
    moment = _now(now)
    try:
        with _transaction(moment) as box:
            box.last_failure = {
                "at": _stamp(moment),
                "error_type": error_type,
                "kind": kind,
                "event_id": "",
            }
    except Exception as exc:  # noqa: BLE001
        _internal_error("note a delivery failure", exc)


# --- visibility -----------------------------------------------------------


def summarize(now: datetime.datetime | None = None) -> Summary:
    """Read-only view for doctor and the briefings."""
    moment = _now(now)
    box, corrupt = _read(outbox_path())
    summary = Summary()
    pending = [e for e in box.events if e.status == STATUS_PENDING]
    summary.pending = len(pending)
    times = [t for t in (_parse(e.created) for e in pending) if t is not None]
    if times:
        oldest = min(times)
        summary.oldest_pending = _stamp(oldest)
        summary.stale_pending = sum(
            1 for t in times if moment - t > STALE_PENDING_AFTER
        )
    for event in box.dead:
        created = _parse(event.created)
        if created is None or moment - created <= DEAD_VISIBLE_FOR:
            summary.dead += 1
    summary.last_error_type = box.last_failure.get("error_type", "")
    summary.last_failure_at = box.last_failure.get("at", "")
    backup = recent_corrupt_backup(moment)
    if backup is not None:
        summary.corrupt_backup = backup.name
    if corrupt:
        summary.outbox_corrupt = True
        summary.last_error_type = "OutboxCorrupt"
    return summary


def has_trouble(summary: Summary) -> bool:
    """Something the owner should see: undelivered, stuck or a corrupt outbox.

    A recovered corruption keeps showing while its backup is recent; an old
    ``last_failure`` of OutboxCorrupt alone does not keep the alarm on forever.
    """
    return bool(
        summary.dead
        or summary.stale_pending
        or summary.outbox_corrupt
        or summary.corrupt_backup
    )


def failure_line(now: datetime.datetime | None = None) -> str | None:
    """One line for the briefings, or None when alerts are flowing."""
    summary = summarize(now)
    if not has_trouble(summary):
        return None
    parts = []
    if summary.dead:
        parts.append(f"{summary.dead} undelivered")
    if summary.stale_pending:
        parts.append(f"{summary.stale_pending} stuck")
    if summary.outbox_corrupt:
        parts.append("outbox unreadable")
    elif summary.corrupt_backup:
        parts.append(f"a corrupt outbox was backed up as {summary.corrupt_backup}")
    cause = (
        f" (last error: {summary.last_error_type})" if summary.last_error_type else ""
    )
    return f"Alerts failing: {', '.join(parts)}{cause}"
