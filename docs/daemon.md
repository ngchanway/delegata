# Running the daemon

`delegata daemon start` polls `$DELEGATA_HOME` and runs queued tasks that do not need approval. `--cycles 1` does one pass and exits, which is the right shape for a scheduler: no stale pid file, and a missed run simply happens on the next wake.

```bash
uv run delegata init
uv run --directory /path/to/delegata delegata daemon start --cycles 1
```

`delegata doctor` prints the active home and the last successful cycle, recorded in `$DELEGATA_HOME/logs/daemon-status.json`. The daemon also appends `$DELEGATA_HOME/logs/daemon.log` and rotates it past 1 MiB, keeping `daemon.log.1`.

Each cycle the daemon also records any task newly waiting for approval, and every failed run, in the alert outbox (`$DELEGATA_HOME/notifications/`). It never sends anything itself and never reads the Telegram token: the Telegram bot delivers the alerts (see [notifications.md](notifications.md)). `daemon-status.json` has `ok: false` and a `failed` count when a cycle had a failed run, and `daemon.log` lines end with `failed=N`.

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
