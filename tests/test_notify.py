"""Notification outbox (#11): recording, dedup, backoff, scrub, daemon and run hooks."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from click.testing import CliRunner
from delegata import daemon as daemon_mod
from delegata import notify
from delegata import run as run_mod
from delegata.cli.main import main as cli_main
from delegata.daemon import Daemon, read_daemon_status
from delegata.markdown import write_task_file
from delegata.paths import PATHS
from tests.conftest import make_task, require

T0 = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)


def at(minutes: float = 0) -> datetime:
    return T0 + timedelta(minutes=minutes)


def write_work_task(task):
    path = PATHS.work / f"{task.frontmatter.id}.md"
    write_task_file(path, task.frontmatter, task.body)
    return path


def read_box() -> dict[str, Any]:
    return json.loads(notify.outbox_path().read_text(encoding="utf-8"))


# --- scrub ------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "boom sk-ant-api03-abcdefghijklmnop failed",
        "key AIzaSyA1234567890abcdefghijklmnopqrstu rejected",
        "ghp_abcdefghijklmnopqrstuvwxyz123456 leaked",
        "github_pat_11ABCDEFG0abcdefghijklmnop_xyz",
        "Authorization: Bearer abcdefgh12345678",
        "header basic dXNlcjpwYXNzd29yZA== sent",
        "GET https://user:hunter2@example.com/path failed",
        "api_key=supersecretvalue99 was wrong",
        "token: abc123xyz and more",
        "bot 123456789:AAHdqTcvCH1vGWJxfSeofSAs0K5PALDsaw12 broke",
        # Built from pieces so the source holds no literal key-shaped string.
        "AKIA" + "ABCDEFGHIJKLMNOP" + " is an aws key",
        ".".join(["eyJhbGciOiJIUzI1NiJ9", "eyJzdWIiOiIxMjM0NTY3ODkw", "abcdefghijk"]),
        "opaque Zk9d8Qw7Er6Ty5Ui4Op3As2Df1Gh0Jk9L token string",
    ],
)
def test_scrub_removes_secret_shapes(text):
    cleaned = notify.scrub(text)
    for secret in (
        "abcdefghijklmnop",
        "AIzaSy",
        "ghp_",
        "github_pat_11",
        "abcdefgh12345678",
        "dXNlcjpwYXNzd29yZA",
        "hunter2",
        "supersecretvalue99",
        "abc123xyz",
        "AAHdqTcvCH1v",
        "AKIAABCDEFGH",
        "eyJhbGci",
        "Zk9d8Qw7Er6Ty5Ui4Op3As2Df1Gh0Jk9L",
    ):
        assert secret not in cleaned
    assert "[redacted]" in cleaned


def test_scrub_keeps_ordinary_text_and_task_ids():
    text = "Run failed for 2026-06-01-write-the-quarterly-summary-report in 3 steps"
    assert notify.scrub(text) == text


def test_one_line_takes_first_line_and_truncates():
    assert notify.one_line("\n\n  first line  \nsecond") == "first line"
    long = notify.one_line("x" * 500, limit=50)
    assert len(long) == 50 and long.endswith("…")
    assert notify.one_line(None) == ""


# --- recording and dedup ------------------------------------------------------


def test_run_failed_records_scrubbed_first_line_only(tmp_paths):
    task = make_task(task_id="t1", title="Summarise notes", last_run="r1")
    event = notify.record_run_failed(
        task, "Bad key sk-ant-api03-abcdefghijklmnop\nTraceback: secret", now=at()
    )
    assert event is not None
    assert event.kind == "run_failed" and event.task_id == "t1"
    assert event.title == "Summarise notes"
    assert "sk-ant" not in event.detail and "Traceback" not in event.detail
    stored = read_box()["events"][0]
    assert stored["status"] == "pending" and stored["attempts"] == 0
    assert "sk-ant" not in json.dumps(read_box())


def test_each_failed_attempt_is_its_own_event_but_same_attempt_is_deduped(tmp_paths):
    first = make_task(task_id="t1", last_run="2026-06-01T12:00:00+00:00")
    assert notify.record_run_failed(first, "boom", now=at()) is not None
    assert notify.record_run_failed(first, "boom", now=at(1)) is None
    second = make_task(task_id="t1", last_run="2026-06-01T13:00:00+00:00")
    assert notify.record_run_failed(second, "boom", now=at(60)) is not None
    assert len(read_box()["events"]) == 2


def test_setup_failures_repeat_at_most_once_per_window(tmp_paths):
    task = make_task(task_id="t1")
    assert (
        notify.record_run_failed(task, "KEY missing", setup=True, now=at()) is not None
    )
    # The daemon hits the same queued task every cycle.
    for minute in (1, 30, 300):
        assert (
            notify.record_run_failed(task, "KEY missing", setup=True, now=at(minute))
            is None
        )
    assert (
        notify.record_run_failed(task, "KEY missing", setup=True, now=at(7 * 60))
        is not None
    )
    # A different error is a different problem.
    assert (
        notify.record_run_failed(task, "other", setup=True, now=at(7 * 60 + 1))
        is not None
    )


def test_confidential_task_stores_no_title_or_detail(tmp_paths):
    task = make_task(task_id="t1", title="Acme merger plan", last_run="r1")
    with patch("delegata.notify._confidential", return_value=True):
        event = notify.record_run_failed(task, "Acme exploded", now=at())
    assert event is not None
    assert event.confidential and event.title == "" and event.detail == ""
    assert "Acme" not in notify.outbox_path().read_text(encoding="utf-8")


def test_confidential_check_fails_closed(tmp_paths):
    task = make_task(task_id="t1", title="Anything", last_run="r1")
    with patch(
        "delegata.telegram.redact.task_is_confidential", side_effect=ValueError("bad")
    ):
        event = notify.record_run_failed(task, "oops", now=at())
    assert event is not None and event.confidential and event.title == ""


def test_recording_never_raises_and_reports_on_stderr(tmp_paths, capsys):
    task = make_task(task_id="t1", last_run="r1")
    with patch("delegata.notify._transaction", side_effect=OSError("disk full")):
        assert notify.record_run_failed(task, "boom") is None
        assert notify.scan_approvals([make_task(approval="required")]) == []
        assert notify.record_event(kind="x", detail="d", dedup_key="k") is None
    err = capsys.readouterr().err
    assert "could not record a run_failed alert: OSError" in err
    assert "disk full" not in err  # only the error type is printed


def test_corrupt_outbox_is_kept_and_made_visible(tmp_paths):
    notify.outbox_dir().mkdir(parents=True)
    notify.outbox_path().write_text("{not json", encoding="utf-8")
    assert notify.summarize().last_error_type == "OutboxCorrupt"
    assert notify.failure_line() is not None
    notify.record_event(kind="run_failed", detail="d", dedup_key="k", now=at())
    kept = list(notify.outbox_dir().glob("outbox.corrupt-*"))
    assert len(kept) == 1
    assert read_box()["last_failure"]["error_type"] == "OutboxCorrupt"


def test_unreadable_entries_are_skipped_not_fatal(tmp_paths):
    notify.outbox_dir().mkdir(parents=True)
    good = {
        "id": "a",
        "kind": "run_failed",
        "task_id": "t",
        "created": at().isoformat(),
    }
    notify.outbox_path().write_text(
        json.dumps({"events": [good, "junk", {"kind": "no-id"}], "approvals": []}),
        encoding="utf-8",
    )
    assert notify.summarize(at()).pending == 1


# --- approvals waiting ------------------------------------------------------------


def _episode(first_seen: datetime, *, reminded: bool = False) -> dict[str, object]:
    return {"first_seen": notify._stamp(first_seen), "reminded": reminded}


def test_scan_records_first_seen_once_per_episode(tmp_paths):
    waiting = make_task(task_id="gate", title="Send the email", approval="required")
    created = notify.scan_approvals([waiting], now=at())
    assert [e.kind for e in created] == ["approval_waiting"]
    assert read_box()["approvals"] == {"gate": _episode(at())}
    # Still waiting: no second alert, first_seen unchanged.
    assert notify.scan_approvals([waiting], now=at(30)) == []
    assert read_box()["approvals"] == {"gate": _episode(at())}
    # Approved, then required again later: a new episode.
    assert notify.scan_approvals([], now=at(60)) == []
    assert read_box()["approvals"] == {}
    again = notify.scan_approvals([waiting], now=at(90))
    assert len(again) == 1
    assert len(read_box()["events"]) == 2


def test_scan_ignores_auto_and_non_queued(tmp_paths):
    tasks = [
        make_task(task_id="a", approval="auto"),
        make_task(task_id="b", approval="required", status="blocked"),
        make_task(task_id="c", approval="required", status="done"),
    ]
    assert notify.scan_approvals(tasks, now=at()) == []


def test_approve_reject_reopen_starts_new_approval_episode(tmp_paths):
    """Reject restores required; reopen must queue a fresh approval_waiting alert."""
    from delegata.tasks import approve_task, reject_task, reopen_task

    write_work_task(
        make_task(
            task_id="gate",
            title="Deploy the canary",
            task_type="ops",
            approval="required",
            body="deploy to production",
            agent="ops-default",
        )
    )
    first = notify.scan_approvals(now=at())
    assert [e.kind for e in first] == ["approval_waiting"]

    require(approve_task("gate"))
    assert notify.scan_approvals(now=at(1)) == []
    assert read_box()["approvals"] == {}

    require(reject_task("gate", "not yet"))
    # Blocked + required: still not waiting.
    assert notify.scan_approvals(now=at(2)) == []
    assert read_box()["approvals"] == {}

    reopened, error = reopen_task("gate")
    assert error is None
    assert reopened is not None
    assert reopened.frontmatter.approval == "required"
    assert reopened.frontmatter.status == "queued"

    second = notify.scan_approvals(now=at(3))
    assert [e.kind for e in second] == ["approval_waiting"]
    assert read_box()["approvals"] == {"gate": _episode(at(3))}
    assert len(read_box()["events"]) == 2


def test_manual_required_approve_reject_reopen_starts_new_approval_episode(tmp_paths):
    """Explicit knowledge required (no policy keywords) still gets a fresh alert."""
    from delegata.tasks import approve_task, reject_task, reopen_task

    write_work_task(
        make_task(
            task_id="manual",
            title="Review the brief carefully",
            task_type="knowledge",
            approval="required",
            body="summarise the research notes with no external actions",
        )
    )
    assert [e.kind for e in notify.scan_approvals(now=at())] == ["approval_waiting"]

    require(approve_task("manual"))
    assert notify.scan_approvals(now=at(1)) == []
    assert read_box()["approvals"] == {}

    require(reject_task("manual", "not yet"))
    reopened, error = reopen_task("manual")
    assert error is None
    assert reopened is not None
    assert reopened.frontmatter.approval == "required"
    assert reopened.frontmatter.gated is True
    assert reopened.frontmatter.status == "queued"

    second = notify.scan_approvals(now=at(2))
    assert [e.kind for e in second] == ["approval_waiting"]
    assert read_box()["approvals"] == {"manual": _episode(at(2))}
    assert len(read_box()["events"]) == 2


def test_scan_reads_work_dir_by_default(tmp_paths):
    write_work_task(make_task(task_id="gate", approval="required"))
    assert len(notify.scan_approvals(now=at())) == 1


def test_legacy_string_approval_episode_is_read(tmp_paths):
    """Part-1 outboxes stored first_seen as a bare string."""
    write_work_task(make_task(task_id="gate", approval="required"))
    notify.outbox_dir().mkdir(parents=True, exist_ok=True)
    notify.outbox_path().write_text(
        json.dumps(
            {
                "events": [],
                "dead": [],
                "approvals": {"gate": notify._stamp(at())},
                "last_failure": {},
            }
        ),
        encoding="utf-8",
    )
    assert notify.scan_approvals(now=at(30)) == []
    assert read_box()["approvals"] == {"gate": _episode(at())}


# --- reminder and timeout ------------------------------------------------------------


def test_reminder_fires_once_after_four_hours(tmp_paths):
    write_work_task(
        make_task(task_id="gate", title="Send the email", approval="required")
    )
    assert [e.kind for e in notify.scan_approvals(now=at())] == ["approval_waiting"]
    # Just under 4h: still quiet.
    assert notify.scan_approvals(now=at(4 * 60 - 1)) == []
    assert read_box()["approvals"]["gate"]["reminded"] is False

    reminded = notify.scan_approvals(now=at(4 * 60))
    assert [e.kind for e in reminded] == ["approval_reminder"]
    assert reminded[0].detail == "Still waiting after 4h"
    assert read_box()["approvals"]["gate"]["reminded"] is True
    # Later cycles do not repeat the reminder.
    assert notify.scan_approvals(now=at(4 * 60 + 30)) == []
    assert notify.scan_approvals(now=at(8 * 60)) == []
    kinds = [e["kind"] for e in read_box()["events"]]
    assert kinds.count("approval_reminder") == 1


def test_timeout_blocks_and_queues_alert_once(tmp_paths):
    from delegata.tasks import find_task_by_id

    write_work_task(
        make_task(
            task_id="gate",
            title="Deploy the canary",
            approval="required",
            task_type="ops",
            agent="ops-default",
            body="deploy to production",
        )
    )
    assert [e.kind for e in notify.scan_approvals(now=at())] == ["approval_waiting"]
    assert [e.kind for e in notify.scan_approvals(now=at(4 * 60))] == [
        "approval_reminder"
    ]
    # After the reminder, quiet until timeout.
    assert notify.scan_approvals(now=at(24 * 60 - 1)) == []

    timed = notify.scan_approvals(now=at(24 * 60))
    assert [e.kind for e in timed] == ["approval_timeout"]
    assert "stays blocked until approved" in (timed[0].detail or "")
    blocked = require(find_task_by_id("gate"))
    assert blocked.frontmatter.status == "blocked"
    assert blocked.frontmatter.approval == "required"
    assert blocked.frontmatter.gated is True
    assert blocked.frontmatter.last_error is not None
    assert "timed out after 24h" in blocked.frontmatter.last_error.lower()
    assert "gate" not in read_box()["approvals"]

    # No longer queued: further scans do nothing, and the timeout is not repeated.
    assert notify.scan_approvals(now=at(24 * 60 + 30)) == []
    assert [e["kind"] for e in read_box()["events"]].count("approval_timeout") == 1


def test_reopen_after_timeout_keeps_gate_and_starts_new_episode(tmp_paths):
    from delegata.daemon import runnable_queued_tasks
    from delegata.tasks import find_task_by_id, reopen_task

    write_work_task(
        make_task(
            task_id="gate",
            title="Send the email",
            approval="required",
            task_type="ops",
            agent="ops-default",
            body="send email to stakeholders",
            gated=True,
        )
    )
    notify.scan_approvals(now=at())
    notify.scan_approvals(now=at(24 * 60))
    blocked = require(find_task_by_id("gate"))
    assert blocked.frontmatter.status == "blocked"
    assert blocked.frontmatter.approval == "required"

    reopened, error = reopen_task("gate")
    assert error is None and reopened is not None
    assert reopened.frontmatter.status == "queued"
    assert reopened.frontmatter.approval == "required"
    assert reopened.frontmatter.gated is True
    # Daemon must not pick it up until approved.
    assert runnable_queued_tasks(10) == []

    second = notify.scan_approvals(now=at(24 * 60 + 1))
    assert [e.kind for e in second] == ["approval_waiting"]
    assert read_box()["approvals"] == {"gate": _episode(at(24 * 60 + 1))}


def test_confidential_reminder_and_timeout_redact_outbox(tmp_paths):
    write_work_task(
        make_task(
            task_id="2026-06-01-acme-merger",
            title="Acme merger plan",
            approval="required",
            project="client-alpha",
        )
    )
    with patch("delegata.notify._confidential", return_value=True):
        notify.scan_approvals(now=at())
        reminder = notify.scan_approvals(now=at(4 * 60))
        assert [e.kind for e in reminder] == ["approval_reminder"]
        assert reminder[0].confidential
        assert reminder[0].title == "" and reminder[0].detail == ""
        timed = notify.scan_approvals(now=at(24 * 60))
        assert [e.kind for e in timed] == ["approval_timeout"]
        assert timed[0].confidential
        assert timed[0].title == "" and timed[0].detail == ""
    raw = notify.outbox_path().read_text(encoding="utf-8")
    # Titles and detail stay empty; the task id still keys the episode.
    assert "Acme merger plan" not in raw
    assert '"title": ""' in raw and '"detail": ""' in raw


def test_reminder_skipped_when_disabled_in_policy(tmp_paths, monkeypatch):
    from delegata.policy import ApprovalWaitingPolicy

    write_work_task(make_task(task_id="gate", approval="required"))
    notify.scan_approvals(now=at())
    monkeypatch.setattr(
        "delegata.policy.approval_waiting_policy",
        lambda: ApprovalWaitingPolicy(
            reminder_after=None,
            timeout_after=timedelta(hours=24),
            fallback="stay_blocked",
            reminder_hours=None,
            timeout_hours=24.0,
        ),
    )
    assert notify.scan_approvals(now=at(4 * 60)) == []
    assert notify.scan_approvals(now=at(24 * 60))[0].kind == "approval_timeout"


# --- delivery bookkeeping ------------------------------------------------------------


def _pending(tmp_paths, n=1, base=None) -> list[notify.Event]:
    events = []
    for i in range(n):
        event = notify.record_event(
            kind="run_failed",
            detail=f"d{i}",
            dedup_key=f"k{i}",
            task_id=f"t{i}",
            now=base or at(),
        )
        assert event is not None
        events.append(event)
    return events


def test_claim_due_respects_next_attempt(tmp_paths):
    (event,) = _pending(tmp_paths)
    assert [e.id for e in notify.claim_due(at())] == [event.id]
    notify.record_delivery(
        delivered={},
        failures={event.id: notify.SendFailure("TimedOut")},
        targets=[1],
        now=at(),
    )
    assert notify.claim_due(at(0.5)) == []
    assert [e.id for e in notify.claim_due(at(1))] == [event.id]


def test_backoff_1_5_30_30_then_dead_after_five_attempts(tmp_paths):
    (event,) = _pending(tmp_paths)
    now = at()
    waits = []
    died: list[notify.Event] = []
    for attempt in range(1, 6):
        died = notify.record_delivery(
            delivered={},
            failures={event.id: notify.SendFailure("NetworkError")},
            targets=[1],
            now=now,
        )
        if attempt < 5:
            assert died == []
            stored = next(e for e in read_box()["events"] if e["id"] == event.id)
            assert stored["attempts"] == attempt
            wait = require(notify._parse(stored["next_attempt"])) - now
            waits.append(int(wait.total_seconds() // 60))
            now += wait
    assert waits == [1, 5, 30, 30]
    assert [d.id for d in died] == [event.id]
    box = read_box()
    assert [e["id"] for e in box["dead"]] == [event.id]
    assert box["dead"][0]["status"] == "dead"
    assert box["dead"][0]["last_error_type"] == "NetworkError"


def test_dead_event_queues_notifier_failed_once(tmp_paths):
    (event,) = _pending(tmp_paths)
    for _ in range(5):
        notify.record_delivery(
            delivered={},
            failures={event.id: notify.SendFailure("Forbidden")},
            targets=[1],
            now=at(),
        )
    events = read_box()["events"]
    assert [e["kind"] for e in events] == ["notifier_failed"]
    assert (
        "run_failed alert for t0 was not delivered after 5 attempt(s)"
        in events[0]["detail"]
    )
    assert "Forbidden" in events[0]["detail"]


def test_a_dead_notifier_failed_does_not_spawn_another(tmp_paths):
    event = notify.record_event(
        kind="notifier_failed", detail="d", dedup_key="nf1", now=at()
    )
    assert event is not None
    for _ in range(5):
        notify.record_delivery(
            delivered={},
            failures={event.id: notify.SendFailure("Forbidden")},
            targets=[1],
            now=at(),
        )
    box = read_box()
    assert box["events"] == [] and len(box["dead"]) == 1


def test_retry_after_waits_without_using_an_attempt(tmp_paths):
    (event,) = _pending(tmp_paths)
    notify.record_delivery(
        delivered={},
        failures={event.id: notify.SendFailure("RetryAfter", retry_after=42)},
        targets=[1],
        now=at(),
    )
    stored = read_box()["events"][0]
    assert stored["attempts"] == 0
    assert require(notify._parse(stored["next_attempt"])) - at() == timedelta(
        seconds=42
    )


def test_event_completes_only_when_every_target_has_it(tmp_paths):
    (event,) = _pending(tmp_paths)
    notify.record_delivery(
        delivered={1: [event.id]}, failures={}, targets=[1, 2], now=at()
    )
    assert read_box()["events"][0]["status"] == "pending"
    assert read_box()["events"][0]["delivered_to"] == [1]
    notify.record_delivery(
        delivered={2: [event.id]}, failures={}, targets=[1, 2], now=at()
    )
    assert read_box()["events"][0]["status"] == "sent"
    assert notify.claim_due(at(5)) == []


def test_pending_too_long_expires_to_dead(tmp_paths):
    _pending(tmp_paths)
    due = notify.claim_due(at(60 * 24 * 8))
    assert [e.kind for e in due] == ["notifier_failed"]
    box = read_box()
    assert box["dead"][0]["note"] == "expired before delivery"
    assert box["events"][0]["kind"] == "notifier_failed"


def test_finished_events_and_old_dead_are_pruned(tmp_paths):
    (event,) = _pending(tmp_paths)
    notify.record_delivery(
        delivered={1: [event.id]}, failures={}, targets=[1], now=at()
    )
    notify.record_event(
        kind="run_failed", detail="d", dedup_key="later", now=at(60 * 24 * 15)
    )
    ids = [e["id"] for e in read_box()["events"]]
    assert event.id not in ids


def test_mark_skipped_closes_events(tmp_paths):
    (event,) = _pending(tmp_paths)
    notify.mark_skipped([event.id], "approved", now=at())
    assert read_box()["events"][0]["status"] == "skipped"
    assert notify.claim_due(at(5)) == []


# --- visibility -----------------------------------------------------------------------


def test_summary_and_failure_line(tmp_paths):
    assert notify.failure_line(at()) is None
    (event,) = _pending(tmp_paths)
    assert notify.failure_line(at(5)) is None  # pending but fresh
    summary = notify.summarize(at(20))
    assert summary.pending == 1 and summary.stale_pending == 1
    assert notify.failure_line(at(20)) == "Alerts failing: 1 stuck"
    for _ in range(5):
        notify.record_delivery(
            delivered={},
            failures={event.id: notify.SendFailure("TimedOut")},
            targets=[1],
            now=at(),
        )
    line = notify.failure_line(at(1))
    assert line is not None
    assert line.startswith("Alerts failing: 1 undelivered")
    assert "last error: TimedOut" in line
    # Old dead alerts stop nagging after a week.
    assert notify.summarize(at(60 * 24 * 8)).dead == 0


# --- run.py hooks ----------------------------------------------------------------------


def _error_result(error):
    return {"status": "error", "summary": "", "error": error, "runId": "r"}


@pytest.mark.asyncio
async def test_engine_error_records_run_failed(tmp_paths, sample_agent):
    write_work_task(make_task(task_id="task-fail", title="Fail me"))
    engine = MagicMock()
    engine.run = AsyncMock(return_value=_error_result("API key not valid.\nmore"))
    with patch.object(run_mod, "get_engine", return_value=engine):
        await run_mod.run_task("task-fail")
    (event,) = read_box()["events"]
    assert (event["kind"], event["task_id"]) == ("run_failed", "task-fail")
    assert event["detail"] == "API key not valid."


@pytest.mark.asyncio
async def test_engine_exception_records_run_failed(tmp_paths, sample_agent):
    write_work_task(make_task(task_id="task-boom"))
    engine = MagicMock()
    engine.run = AsyncMock(side_effect=RuntimeError("connection reset"))
    with patch.object(run_mod, "resolve_backend", return_value=engine):
        await run_mod.run_task("task-boom")
    (event,) = read_box()["events"]
    assert event["detail"] == "connection reset"


@pytest.mark.asyncio
async def test_missing_key_records_run_failed_once_per_window(tmp_paths, sample_agent):
    from delegata.engines.base import BaseRetryEngine

    write_work_task(make_task(task_id="task-nokey"))

    class NoKeyEngine(BaseRetryEngine):
        engine_name = "gemini"
        display_name = "Gemini"

        def _get_api_key(self) -> str:
            raise ValueError("GEMINI_API_KEY is not set.\nSet it with: ...")

        async def _execute(self, prompt, model, api_key):
            raise AssertionError("should not execute")

    with patch.object(run_mod, "get_engine", return_value=NoKeyEngine()):
        await run_mod.run_task("task-nokey")
        await run_mod.run_task("task-nokey")
    events = read_box()["events"]
    assert len(events) == 1
    assert events[0]["detail"] == "GEMINI_API_KEY is not set."


@pytest.mark.asyncio
async def test_integration_error_records_run_failed(tmp_paths, sample_agent):
    from delegata.integrations import IntegrationRecord

    # Critic off so integrations dispatch in run_task (Layer B would defer them).
    (tmp_paths / "policies" / "rules.yaml").write_text(
        "type_inference:\n  code: [bug]\n  knowledge: [research]\n  ops: [email]\n"
        "default_type: knowledge\napproval:\n  required_types: [ops]\n"
        "  external_action_keywords: []\n"
        "status_after_success:\n  done:\n    - type: knowledge\n      approval: auto\n"
        "auto_done: []\n"
        'critic:\n  mode: "off"\n  max_daily_usd: 0.50\n  timeout_seconds: 60\n',
        encoding="utf-8",
    )
    write_work_task(make_task(task_id="task-int", integrations=["slack-draft"]))
    engine = MagicMock()
    engine.run = AsyncMock(
        return_value={
            "status": "completed",
            "summary": "ok",
            "error": None,
            "runId": "r",
        }
    )
    records = [IntegrationRecord("slack-draft", "error", "disk full")]
    with (
        patch.object(run_mod, "get_engine", return_value=engine),
        patch("delegata.integrations.dispatch_integrations", return_value=records),
    ):
        await run_mod.run_task("task-int")
    (event,) = read_box()["events"]
    assert event["detail"] == "Integration 'slack-draft' failed: disk full"


@pytest.mark.asyncio
async def test_successful_run_records_nothing(tmp_paths, sample_agent):
    write_work_task(make_task(task_id="task-ok"))
    engine = MagicMock()
    engine.run = AsyncMock(
        return_value={
            "status": "completed",
            "summary": "ok",
            "error": None,
            "runId": "r",
        }
    )
    with patch.object(run_mod, "get_engine", return_value=engine):
        await run_mod.run_task("task-ok")
    assert not notify.outbox_path().exists()


# --- daemon ------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_daemon_notices_waiting_approvals_and_never_touches_the_token(
    tmp_paths, sample_agent
):
    write_work_task(make_task(task_id="gate", approval="required"))
    with (
        patch(
            "delegata.config.get_credential", side_effect=AssertionError("token read")
        ),
        patch("delegata.telegram.config.get_credential", side_effect=AssertionError),
    ):
        await Daemon(interval=0.01, max_cycles=3).run()
    events = read_box()["events"]
    assert [e["kind"] for e in events] == ["approval_waiting"]  # once, not per cycle


@pytest.mark.asyncio
async def test_daemon_status_ok_false_when_a_run_fails(tmp_paths, sample_agent):
    write_work_task(make_task(task_id="task-bad"))
    engine = MagicMock()
    engine.run = AsyncMock(return_value=_error_result("nope"))
    with patch.object(run_mod, "get_engine", return_value=engine):
        await Daemon(interval=0.01, max_cycles=1).run()
    status = read_daemon_status()
    assert status is not None
    assert status["ok"] is False and status["failed"] == 1 and status["ran"] == 1
    assert "failed=1" in (PATHS.logs / "daemon.log").read_text(encoding="utf-8")


@pytest.mark.asyncio
async def test_daemon_status_ok_true_when_runs_succeed(tmp_paths, sample_agent):
    write_work_task(make_task(task_id="task-good"))
    engine = MagicMock()
    engine.run = AsyncMock(
        return_value={
            "status": "completed",
            "summary": "ok",
            "error": None,
            "runId": "r",
        }
    )
    with patch.object(run_mod, "get_engine", return_value=engine):
        await Daemon(interval=0.01, max_cycles=1).run()
    status = read_daemon_status()
    assert status is not None and status["ok"] is True and status["failed"] == 0


@pytest.mark.asyncio
async def test_daemon_counts_and_records_exceptions_from_run_task(
    tmp_paths, sample_agent
):
    write_work_task(make_task(task_id="task-crash", title="Crash"))

    async def crashing(task_id=None, *args, **kwargs):
        raise RuntimeError("unexpected\nTraceback")

    with patch.object(daemon_mod, "run_task", crashing):
        await Daemon(interval=0.01, max_cycles=1).run()
    status = read_daemon_status()
    assert status is not None and status["ok"] is False and status["failed"] == 1
    (event,) = read_box()["events"]
    assert event["detail"] == "RuntimeError: unexpected"


def test_blocked_results_are_not_failures(tmp_paths):
    task = make_task(task_id="t")
    blocked = run_mod.RunResult(status="blocked", task_id="t", message="locked")
    assert daemon_mod.count_failures([task], [blocked]) == 0


# --- doctor and briefing -------------------------------------------------------------------


def _doctor() -> str:
    result = CliRunner().invoke(cli_main, ["doctor"])
    return result.output


def test_doctor_notifications_not_configured_is_a_warning(tmp_paths):
    out = _doctor()
    assert "Notifications:" in out
    assert "Telegram alerts not configured" in out


def test_doctor_reports_pending_dead_and_last_error(tmp_paths):
    (event,) = _pending(tmp_paths, base=datetime.now(tz=UTC))
    for _ in range(5):
        notify.record_delivery(
            delivered={},
            failures={event.id: notify.SendFailure("TimedOut")},
            targets=[1],
            now=datetime.now(tz=UTC),
        )
    result = CliRunner().invoke(cli_main, ["doctor"])
    assert "✗ No undelivered alerts" in result.output
    assert "last error type: TimedOut" in result.output
    assert result.exit_code == 1


def test_doctor_flags_alerts_stuck_pending(tmp_paths):
    notify.record_event(
        kind="run_failed",
        detail="d",
        dedup_key="k",
        now=datetime.now(tz=UTC) - timedelta(minutes=30),
    )
    out = _doctor()
    assert "✗ Alerts waiting to send" in out
    assert "1 pending" in out and "the bot may not be running" in out


def test_doctor_warns_when_last_daemon_cycle_failed(tmp_paths):
    daemon_mod.record_daemon_cycle(ran=2, auto_done=0, failed=1)
    out = _doctor()
    assert "Last daemon cycle had 1 failed run(s)" in out
    assert "Last successful daemon cycle" not in out


def test_briefing_shows_alert_failures_only_when_there_are_any(tmp_paths):
    out = CliRunner().invoke(cli_main, ["briefing"]).output
    assert "Alerts failing" not in out
    (event,) = _pending(tmp_paths, base=datetime.now(tz=UTC))
    for _ in range(5):
        notify.record_delivery(
            delivered={},
            failures={event.id: notify.SendFailure("TimedOut")},
            targets=[1],
            now=datetime.now(tz=UTC),
        )
    out = CliRunner().invoke(cli_main, ["briefing"]).output
    assert "Alerts failing: 1 undelivered" in out


# --- corrupt outbox recovery ---------------------------------------------------------


def _corrupt_outbox() -> None:
    notify.outbox_dir().mkdir(parents=True, exist_ok=True)
    notify.outbox_path().write_text("{not json", encoding="utf-8")


def _backups() -> list[Path]:
    return sorted(notify.outbox_dir().glob("outbox.corrupt-*"))


def test_failed_write_on_a_corrupt_outbox_stays_visible(tmp_paths, capsys):
    _corrupt_outbox()
    with patch("delegata.notify._write", side_effect=OSError("disk full")):
        assert (
            notify.record_event(kind="run_failed", detail="d", dedup_key="k", now=at())
            is None
        )
    assert "could not record a run_failed alert: OSError" in capsys.readouterr().err
    # The unreadable original is still in place (copied, not moved) ...
    assert notify.outbox_path().read_text(encoding="utf-8") == "{not json"
    assert len(_backups()) == 1
    # ... so the trouble is still reported.
    summary = notify.summarize(at())
    assert summary.outbox_corrupt and summary.last_error_type == "OutboxCorrupt"
    assert notify.has_trouble(summary)
    line = notify.failure_line(at())
    assert line is not None and "outbox unreadable" in line
    assert "not json" not in line


def test_retried_transactions_reuse_one_backup_then_recover(tmp_paths):
    _corrupt_outbox()
    with patch("delegata.notify._write", side_effect=OSError("disk full")):
        for minute in range(3):
            notify.record_event(
                kind="run_failed", detail="d", dedup_key=f"k{minute}", now=at(minute)
            )
    assert len(_backups()) == 1  # identical content is not backed up again

    event = notify.record_event(
        kind="run_failed", detail="d", dedup_key="ok", now=at(5)
    )
    assert event is not None
    box = read_box()
    assert [e["id"] for e in box["events"]] == [event.id]
    assert box["last_failure"]["error_type"] == "OutboxCorrupt"
    assert len(_backups()) == 1
    assert _backups()[0].read_text(encoding="utf-8") == "{not json"
    summary = notify.summarize(at(5))
    assert not summary.outbox_corrupt
    assert summary.corrupt_backup == _backups()[0].name
    line = notify.failure_line(at(5))
    assert line is not None
    assert f"a corrupt outbox was backed up as {_backups()[0].name}" in line


def test_only_recent_corrupt_backups_flag_trouble(tmp_paths):
    notify.record_event(kind="run_failed", detail="d", dedup_key="k", now=at())
    old = (
        notify.outbox_dir()
        / f"outbox.corrupt-{int((at() - timedelta(days=8)).timestamp())}"
    )
    old.write_text("old", encoding="utf-8")
    summary = notify.summarize(at())
    assert summary.corrupt_backup == "" and not notify.has_trouble(summary)
    assert notify.failure_line(at()) is None

    recent = (
        notify.outbox_dir()
        / f"outbox.corrupt-{int((at() - timedelta(days=2)).timestamp())}"
    )
    recent.write_text("recent", encoding="utf-8")
    summary = notify.summarize(at())
    assert summary.corrupt_backup == recent.name and notify.has_trouble(summary)


def test_backup_age_falls_back_to_mtime(tmp_paths):
    import os

    notify.outbox_dir().mkdir(parents=True)
    odd = notify.outbox_dir() / "outbox.corrupt-manual"
    odd.write_text("x", encoding="utf-8")
    ten_days_ago = (at() - timedelta(days=10)).timestamp()
    os.utime(odd, (ten_days_ago, ten_days_ago))
    assert notify.recent_corrupt_backup(at()) is None
    os.utime(odd, (at().timestamp(), at().timestamp()))
    assert notify.recent_corrupt_backup(at()) == odd


def test_an_old_outbox_corrupt_last_failure_alone_does_not_nag(tmp_paths):
    _corrupt_outbox()
    notify.record_event(kind="run_failed", detail="d", dedup_key="k", now=at())
    for backup in _backups():
        backup.unlink()
    summary = notify.summarize(at())
    assert summary.last_error_type == "OutboxCorrupt"  # still shown as context
    assert not notify.has_trouble(summary)


def test_doctor_reports_unreadable_and_backed_up_outbox(tmp_paths):
    _corrupt_outbox()
    with patch("delegata.notify._write", side_effect=OSError("disk full")):
        notify.record_event(kind="run_failed", detail="d", dedup_key="k")
    result = CliRunner().invoke(cli_main, ["doctor"])
    assert "✗ Alert outbox readable" in result.output
    assert f"notifications/{_backups()[0].name}" in result.output
    assert "not json" not in result.output
    assert result.exit_code == 1

    notify.record_event(kind="run_failed", detail="d", dedup_key="k2")
    out = _doctor()
    assert "A corrupt alert outbox was found and backed up as" in out
    assert "✗ Alert outbox readable" not in out
