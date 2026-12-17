# Failure and approval alerts

Delegata tells you on Telegram when a run fails or a task is waiting for your approval, reminds you if that wait stretches on, times out a wait that nobody answers (fail-closed), and tells you when an alert itself could not be delivered. This is issue #11 (AGENTSEC04-BP02: reviewers need to know when a decision is waiting, a pending approval needs a timeout path, and a missing alert must never be silent).

The channel is your own Telegram bot (see [telegram.md](telegram.md)), sent only to the allow-listed private chats. Nothing else is sent anywhere. A notice to your own chat is not an external message, so it needs no approval (see `policies/delegation.md`).

## What you get

| Event | When |
|---|---|
| `run_failed` | A run fails: a missing API key, an engine error, an unexpected exception, or a failed integration. |
| `approval_waiting` | The daemon notices a task with `approval: required` that is queued. |
| `approval_reminder` | The same wait is still queued after the reminder duration (default **4 hours**). One reminder per episode. |
| `approval_timeout` | The wait reached the timeout (default **24 hours**). The task is set to `status: blocked` with `approval: required` (and sticky `gated`); it is never auto-approved. |
| `notifier_failed` | An alert could not be delivered after 5 attempts, or a held Telegram reply was dropped after 5 attempts. |

Alerts ignore quiet hours. The daily briefing and held replies still follow them.

An `approval_waiting` or `approval_reminder` alert carries the same **Approve** and **Reject** buttons as a task card. High-risk tasks still need the second **Confirm** tap. If the task is approved, rejected, or removed before the alert is sent, the alert is dropped. Timeout alerts are informational (the task is already blocked) and have no buttons — reopen or retry, then approve.

Several alerts in one 60-second tick arrive as one numbered digest. Buttons then say which line they act on ("Approve 2"), so a button never shows a task id. At most five approvals get buttons; the rest point you at `/list`.

What an alert contains: the event kind, the task id and title, and a short detail line, with key-like strings removed. Tasks tied to a confidential project get a generic line with no id, title or detail (the same rule as the rest of the bot).

## Approval reminder and timeout policy

Configured under `approval` in `policies/rules.yaml` (and validated by `delegata policy validate`):

| Key | Default | Meaning |
|---|---|---|
| `reminder_after_hours` | `4` | Hours after `first_seen` before one reminder. `0` / `false` / `null` disables. |
| `timeout_after_hours` | `24` | Hours after `first_seen` before timeout. `0` / `false` / `null` disables. |
| `timeout_fallback` | `stay_blocked` | Only allowed value today. Never auto-approves. |

When both reminder and timeout are enabled, the reminder must be strictly less than the timeout. Omitted keys use the defaults above. On timeout the task keeps `approval: required` and `gated: true`, so Retry / `reopen_task()` cannot run it without a fresh Approve and starts a new approval episode (new `first_seen`, new waiting alert).

## How it works

```
run.py / daemon.py  ──record──▶  $DELEGATA_HOME/notifications/outbox.json  ◀──drain──  Telegram bot (60 s tick)
```

- `delegata/notify.py` records events. The run loop and the daemon only write to the outbox. They never send anything and never read the bot token.
- The bot (`delegata/telegram/alerts.py`) sends from the outbox. If the bot is not running, alerts wait in the outbox and `delegata doctor` says so.
- The outbox is one JSON file guarded by a lock file, so the daemon, the CLI and the bot can share it. It also records each waiting approval episode (`first_seen`, whether a reminder was sent), so task files need no new field.
- If `outbox.json` cannot be read, the next write copies it to `notifications/outbox.corrupt-<unix time>` and starts a fresh outbox. The original is copied, not moved, so if that write also fails (a full disk, say) the unreadable file stays in place and is still reported. Retries reuse one backup rather than making a new one each time. Alerts in the unreadable file are lost.
- Delivery is at-least-once, on purpose: Telegram has no idempotency key, and a lost alert is worse than a repeated one. Each chat's send is recorded as soon as it succeeds, so a crash between a send and its bookkeeping repeats at most that one chat's digest on the next tick.

### Dedup

- A failed attempt alerts once. The same attempt is never queued twice.
- A setup failure (for example a missing API key) leaves the task queued, so the daemon meets it every cycle. Those alert at most once per 6 hours for the same error.
- An approval alerts once per episode for waiting, once for reminder, and once for timeout. If the task is approved and later needs approval again, that is a new episode. Rejecting a gated task (policy-inferred or explicit `approval: required`, remembered via sticky `gated`) restores `approval: required`, so Retry/reopen starts a new episode (and a new alert) rather than running under a stale Approve. The same applies after a timeout.

### Retries and the dead list

- Sends are capped at one message per second per chat.
- A Telegram 429 waits for the `retry_after` it names and does not use up an attempt.
- Any other failure backs off 1, 5, then 30 minutes (30 again for the fourth), and the fifth failed attempt moves the alert to the **dead** list.
- An alert pending for 7 days is retired the same way.
- Every dead alert queues a `notifier_failed` alert, delivered as soon as Telegram works again. A dead `notifier_failed` does not queue another.
- Dead alerts are kept 30 days and counted in `doctor` and the briefings for 7.

## Where failures show up

- `delegata doctor` has a **Notifications** section: whether Telegram alerts are configured, how many alerts are pending and the oldest one, how many could not be delivered, and the last error type. Alerts pending more than 15 minutes, or any undelivered alert, fail the check.
- `delegata briefing` and the Telegram briefing add an `Alerts failing: ...` line only when something is wrong. Timed-out approvals show as blocked tasks with a timeout `last_error`.
- The daemon records `ok: false` and a `failed` count in `logs/daemon-status.json` when a cycle had a failed run, and doctor warns about it.
- A corrupt outbox shows in `doctor` and both briefings: as a failed check while `outbox.json` is still unreadable, then as a warning naming the backup for 7 days after it was replaced. The backup's contents are never shown.
- `logs/telegram.log` records failures by error type only. Message text is never logged.

## Not in this change

- A record of who approved what and when.
