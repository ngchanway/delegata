# Telegram bot (Phase 1)

The Telegram integration is a **private** bot that uses **long polling**. It does not open a
public webhook or listen on a port. Only user IDs on your allow-list can interact with it.

Credentials and config live in `$DELEGATA_HOME` (default `~/.delegata`), never in the git
checkout:

| Setting | Where |
|---|---|
| Bot token | `$DELEGATA_HOME/.env` as `TELEGRAM_BOT_TOKEN` |
| Allow-list, quiet hours, briefing time, whisper paths | `$DELEGATA_HOME/telegram.yaml` |
| Alert outbox (events, dead list, first-seen times) | `$DELEGATA_HOME/notifications/outbox.json` |
| Ephemeral state (button tokens, held messages) | `$DELEGATA_HOME/telegram-state.json` |
| Operational log (no message bodies) | `$DELEGATA_HOME/logs/telegram.log` |

Environment variables override parts of `telegram.yaml` when set (for example
`DELEGATA_TELEGRAM_ALLOWLIST`, `DELEGATA_TELEGRAM_TIMEZONE`).

## One-time setup

1. In Telegram, talk to [@BotFather](https://t.me/BotFather). Create a bot and copy the token.
2. Find your numeric Telegram user id (for example message [@userinfobot](https://t.me/userinfobot)
   in a private chat).
3. From the Delegata checkout:

```bash
uv run delegata init   # if you have not already
uv run delegata telegram setup --token '<token-from-botfather>' --allow <your-user-id>
```

Optional flags:

- `--confidential <project>` — project names whose task text is summarised generically in Telegram
- `--whisper-bin` / `--whisper-model` — paths to local whisper.cpp
- `--model-fallback` — use a configured LLM engine only when command parsing fails
- `--briefing-time`, `--quiet-start`, `--quiet-end`, `--timezone` — scheduling (defaults: 08:00,
  23:00–07:00, `Asia/Singapore`)

## Whisper.cpp (English voice notes)

Voice notes are **English only**. Audio is downloaded from Telegram, then transcribed on your
machine. Delegata does not call a cloud speech API.

1. Build [whisper.cpp](https://github.com/ggml-org/whisper.cpp) and install `whisper-cli` on your
   `PATH`, or pass `--whisper-bin`.
2. Download `ggml-base.en.bin` from
   [Hugging Face](https://huggingface.co/ggerganov/whisper.cpp) into
   `$DELEGATA_HOME/models/ggml-base.en.bin`, or pass `--whisper-model`.

Install `ffmpeg` if you need format conversion.

## Run the bot

Foreground (typical for first test):

```bash
uv run delegata telegram start
```

The process polls Telegram until you stop it. Tasks created from chat use the same policy layer as
the CLI (`create_task_from_text`, `approve_task`, and so on). Integration adapters still write
drafts only.

### Commands

- `/new <text>` — queue a task in `work/`
- `/tasks` — list recent work items with inline buttons
- `/approve`, `/reject`, `/retry` — same semantics as the CLI, with buttons where useful
- `/briefing` — on-demand summary

High-risk approvals (ops tasks, external-action keywords, sandbox denied patterns) need a second
**Confirm** tap or `confirm` on the approve command. Nothing bypasses `delegata/policy.py`.
Rejecting a task withdraws a prior Approve (sticky `gated` plus policy re-check), so **Retry**
cannot requeue a gated task — including one that only had explicit `approval: required` in
frontmatter — as `approval: auto`; it waits for a fresh approval and a new `approval_waiting` alert.

## Alerts

The bot's 60-second tick also sends failure and approval alerts queued by the daemon and the run loop, to the allow-listed private chats only. They bypass quiet hours, retry with backoff, and show up in `delegata doctor` if they cannot be delivered. Waiting and reminder alerts carry Approve/Reject; timeout alerts are informational after the task was blocked fail-closed. See [notifications.md](notifications.md).

A failed send of a briefing or a held reply no longer loses it: it stays queued and is retried on the next tick, and a held reply that still fails after 5 ticks is dropped and reported as an alert failure.

## macOS (launchd)

Copy `examples/launchd/com.delegata.telegram.plist` to `~/Library/LaunchAgents/` and replace:

- `/ABS/PATH/TO/uv` — output of `which uv`
- `/ABS/PATH/TO/delegata` — this checkout
- `/ABS/PATH/TO/DELEGATA_HOME` — usually `$HOME/.delegata`

```bash
mkdir -p ~/.delegata/logs
launchctl bootstrap "gui/$(id -u)" ~/Library/LaunchAgents/com.delegata.telegram.plist
launchctl print "gui/$(id -u)/com.delegata.telegram"
launchctl bootout "gui/$(id -u)/com.delegata.telegram"
```

Logs: `$DELEGATA_HOME/logs/launchd.telegram.out.log` and `launchd.telegram.err.log`.

The plist is a template. It is not installed by `delegata init`.

## Security notes

- Messages from anyone not on the allow-list are dropped and noted in `telegram.log` (user id only).
- Inline button callback tokens are scoped to the chat (and user) that minted them, expire after
  24 hours, and are capped in `telegram-state.json`. A mismatched or expired tap replies
  `That button expired. Send /tasks.` without mutating another user's token or the task.
  High-risk Confirm pending records are likewise user-scoped. After upgrading from an older
  state file, re-list once (`/tasks`) so cards get fresh scoped tokens.
- Tasks tied to confidential projects (registry `confidential: true`, or names in
  `confidential_projects`) are described generically in Telegram.
- Do not commit tokens, user ids, or client names into the repository.