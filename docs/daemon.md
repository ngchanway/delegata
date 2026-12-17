# Running the daemon

`delegata daemon start` polls `$DELEGATA_HOME` and runs queued tasks that do not need approval. `--cycles 1` does one pass and exits, which is the right shape for a scheduler: no stale pid file, and a missed run simply happens on the next wake.

```bash
uv run delegata init
uv run --directory /path/to/delegata delegata daemon start --cycles 1
```

`delegata doctor` prints the active home and the last successful cycle, recorded in `$DELEGATA_HOME/logs/daemon-status.json`. The daemon also appends `$DELEGATA_HOME/logs/daemon.log` and rotates it past 1 MiB, keeping `daemon.log.1`.

Each cycle the daemon also records any task newly waiting for approval, and every failed run, in the alert outbox (`$DELEGATA_HOME/notifications/`). It never sends anything itself and never reads the Telegram token: the Telegram bot delivers the alerts (see [notifications.md](notifications.md)). `daemon-status.json` has `ok: false` and a `failed` count when a cycle had a failed run, and `daemon.log` lines end with `failed=N`.

### Daily spend cap (`max_daily_cost_usd`)

Optional fail-closed cap in `policies/rules.yaml`:

```yaml
max_daily_cost_usd: null   # disabled; set e.g. 5.0 to enable
```

When set to a finite non-negative number, each daemon cycle sums `cost_usd` from spend-bearing spans in `$DELEGATA_HOME/traces/*.jsonl` whose `started` timestamp falls on the **UTC calendar day** (midnight UTC → next midnight UTC; not the local timezone). Counted kinds are `run` (written by every `run_task` via `write_run_log`), plus `clone_turn` / `critic` / `eval`. `subagent` and `tool` spans are excluded so a spawn that wraps the same run is not double-counted. With the cap enabled the daemon runs candidates **one at a time** and re-checks before each start, so a batch cannot blow past the limit. When today's spend is at or above the cap, further task starts are skipped, the reason is logged, and a `daily_spend_cap` alert is queued. Critic grading and auto-done sweeps still run.

Fail-closed behaviour:

- Invalid / negative / non-finite `max_daily_cost_usd` → `delegata policy validate` fails, and the daemon blocks new runs at runtime (does not treat bad config as “unlimited”).
- `policies/rules.yaml` exists but is unreadable or not valid YAML → daemon blocks new runs (does not fall back to defaults that would disable the cap).
- Unreadable or corrupt trace JSONL (including a bad `cost_usd`) → block new runs rather than treating spend as $0.
- `null` / omitted / `false` → cap disabled.

Tasks with `approval: required` are skipped. Approve them with `delegata approve <task-id>`.

## macOS (launchd)

Copy `examples/launchd/com.delegata.daemon.plist` to `~/Library/LaunchAgents/` and replace the three absolute paths:

- `/ABS/PATH/TO/uv` — output of `which uv`
- `/ABS/PATH/TO/delegata` — the checkout
- `/ABS/PATH/TO/DELEGATA_HOME` — usually `$HOME/.delegata`

The job uses `StartCalendarInterval` every five minutes so a run missed while the Mac was asleep is started on wake. `RunAtLoad` also runs one cycle at login. Logs go to `launchd.out.log` and `launchd.err.log` under the home `logs/` directory. Those two files are outside the daemon's own rotation. A `newsyslog` snippet:

```
# Replace the path with the logs directory under your home.
~/.delegata/logs/launchd.out.log  username:staff 644 2 1000 * JN
~/.delegata/logs/launchd.err.log  username:staff 644 2 1000 * JN
```

Put that in `/etc/newsyslog.d/delegata.conf` if you want the system to rotate them. Do not commit a real home path.

Install and stop:

```bash
mkdir -p ~/.delegata/logs
launchctl bootstrap "gui/$(id -u)" ~/Library/LaunchAgents/com.delegata.daemon.plist
launchctl print "gui/$(id -u)/com.delegata.daemon"
launchctl bootout "gui/$(id -u)/com.delegata.daemon"
```

The plist is a template. It is not installed by `delegata init`.

## Linux (systemd user timer)

Copy `examples/systemd/delegata.service` and `delegata.timer` to `~/.config/systemd/user/`, replace `/path/to/delegata`, then:

```bash
systemctl --user daemon-reload
systemctl --user enable --now delegata.timer
systemctl --user status delegata.timer
```

`Persistent=true` runs a missed tick after the machine wakes. Logs go to the user journal (`journalctl --user -u delegata.service`).
