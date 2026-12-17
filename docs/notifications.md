# Failure and approval alerts

Delegata tells you on Telegram when a run fails or a task is waiting for your approval, and when an alert itself could not be delivered. This is part of issue #11 (AGENTSEC04-BP02: reviewers need to know when a decision is waiting, and a missing alert must never be silent).

The channel is your own Telegram bot (see [telegram.md](telegram.md)), sent only to the allow-listed private chats. Nothing else is sent anywhere. A notice to your own chat is not an external message, so it needs no approval (see `policies/delegation.md`).

## What you get

| Event | When |
|---|---|
| `run_failed` | A run fails: a missing API key, an engine error, an unexpected exception, or a failed integration. |
| `approval_waiting` | The daemon notices a task with `approval: required` that is queued. |
| `notifier_failed` | An alert could not be delivered after 5 attempts, or a held Telegram reply was dropped after 5 attempts. |

Alerts ignore quiet hours. The daily briefing and held replies still follow them.

An approval alert carries the same **Approve** and **Reject** buttons as a task card. High-risk tasks still need the second **Confirm** tap. If the task is approved some other way before the alert is sent, the alert is dropped.

Several alerts in one 60-second tick arrive as one numbered digest. Buttons then say which line they act on ("Approve 2"), so a button never shows a task id. At most five approvals get buttons; the rest point you at `/list`.

What an alert contains: the event kind, the task id and title, and the first line of the error, with key-like strings removed. Tasks tied to a confidential project get a generic line with no id, title or error text (the same rule as the rest of the bot).

## How it works

```
run.py / daemon.py  ──record──▶  $DELEGATA_HOME/notifications/outbox.json  ◀──drain──  Telegram bot (60 s tick)
```

- `delegata/notify.py` records events. The run loop and the daemon only write to the outbox. They never send anything and never read the bot token.
- The bot (`delegata/telegram/alerts.py`) sends from the outbox. If the bot is not running, alerts wait in the outbox and `delegata doctor` says so.
- The outbox is one JSON file guarded by a lock file, so the daemon, the CLI and the bot can share it. It also records when each waiting approval was first noticed (`first_seen`), so task files need no new field.
- If `outbox.json` cannot be read, the next write copies it to `notifications/outbox.corrupt-<unix time>` and starts a fresh outbox. The original is copied, not moved, so if that write also fails (a full disk, say) the unreadable file stays in place and is still reported. Retries reuse one backup rather than making a new one each time. Alerts in the unreadable file are lost.
- Delivery is at-least-once, on purpose: Telegram has no idempotency key, and a lost alert is worse than a repeated one. Each chat's send is recorded as soon as it succeeds, so a crash between a send and its bookkeeping repeats at most that one chat's digest on the next tick.

### Dedup

- A failed attempt alerts once. The same attempt is never queued twice.
- A setup failure (for example a missing API key) leaves the task queued, so the daemon meets it every cycle. Those alert at most once per 6 hours for the same error.
- An approval alerts once per episode. If the task is approved and later needs approval again, that is a new episode. Rejecting a gated task (policy-inferred or explicit `approval: required`, remembered via sticky `gated`) restores `approval: required`, so Retry/reopen starts a new episode (and a new alert) rather than running under a stale Approve.

### Retries and the dead list

- Sends are capped at one message per second per chat.
- A Telegram 429 waits for the `retry_after` it names and does not use up an attempt.
- Any other failure backs off 1, 5, then 30 minutes (30 again for the fourth), and the fifth failed attempt moves the alert to the **dead** list.
- An alert pending for 7 days is retired the same way.
- Every dead alert queues a `notifier_failed` alert, delivered as soon as Telegram works again. A dead `notifier_failed` does not queue another.
- Dead alerts are kept 30 days and counted in `doctor` and the briefings for 7.

## Where failures show up

- `delegata doctor` has a **Notifications** section: whether Telegram alerts are configured, how many alerts are pending and the oldest one, how many could not be delivered, and the last error type. Alerts pending more than 15 minutes, or any undelivered alert, fail the check.
- `delegata briefing` and the Telegram briefing add an `Alerts failing: ...` line only when something is wrong.
- The daemon records `ok: false` and a `failed` count in `logs/daemon-status.json` when a cycle had a failed run, and doctor warns about it.
- A corrupt outbox shows in `doctor` and both briefings: as a failed check while `outbox.json` is still unreadable, then as a warning naming the backup for 7 days after it was replaced. The backup's contents are never shown.
- `logs/telegram.log` records failures by error type only. Message text is never logged.

## Not in this change

- A reminder and a timeout for approvals that nobody answers (tracked separately; until then a waiting approval stays blocked and is never approved on its own).
- A record of who approved what and when.
