# Delegata

Delegata is a local, markdown-first personal clone. You talk to a lead agent, it plans and delegates to specialist agents, and the work stays in markdown files on your machine. Adapters only write drafts. Approval gates are policy rules, not model judgement.

Personal notes, tasks, and client-specific agents live in `$DELEGATA_HOME` (default `~/.delegata`), outside this repository. The repository holds the program and generic examples.

## Prerequisites

- Python 3.12 or newer (CI tests 3.12, 3.13, 3.14 and 3.15). The floor is `requires-python` in `pyproject.toml`.
- [uv](https://docs.astral.sh/uv/). After the official installer, put `uv` on your `PATH` (for example `source $HOME/.local/bin/env`, or open a new shell). See the [uv install docs](https://docs.astral.sh/uv/getting-started/installation/).
- `git`

## Quick start

`$DELEGATA_HOME` defaults to `~/.delegata` when unset. Paths below use that default unless you set the variable or passed `--path` to `init`.

### Install the CLI

PyPI Trusted Publishing is wired for release tags; the first upload is expected with **v0.3.0**. Until that release is on PyPI, install from git:

```bash
# After v0.3.0 is on PyPI:
uv tool install delegata

# Until then (or to track main):
uv tool install git+https://github.com/ngchanway/delegata.git

delegata init
delegata doctor
```

### Develop from a checkout

```bash
git clone https://github.com/ngchanway/delegata.git
cd delegata
uv sync --group dev
uv run delegata init
uv run delegata capture "Summarise this repository in three bullets"
uv run delegata triage
uv run delegata status
uv run delegata run --dry-run
```

Then run `uv run delegata doctor` (or `delegata doctor` if you installed with `uv tool install`). Before a key is set it reports "At least one engine configured"; that is expected, and the command exits with code 1. On a fresh wheel install it also flags the example registry's `/path/to/delegata` placeholder until you edit `projects/registry.yaml` (a checkout `init` rewrites that path automatically).

`delegata init` creates `~/.delegata` (including a starter `.env`), copies the example memory files and project registry, and — when you run from a source checkout — rewrites the example repo path to that checkout. To use another directory:

```bash
delegata init --path ~/somewhere/delegata-home
# or from a checkout: uv run delegata init --path ~/somewhere/delegata-home
```

That path is saved in `$XDG_CONFIG_HOME/delegata/config.yaml` (default `~/.config/delegata/config.yaml`). If `DELEGATA_HOME` is set, it wins over the config file.

A dry run does not call a model. To run a task for real, set a key (tests never need one). Any of these work:

```bash
# Interactive prompt (needs a TTY):
delegata config credentials set GEMINI_API_KEY

# One shell only:
export GEMINI_API_KEY=...

# Persist in the home .env that init created (uncomment the key you use):
# edit ~/.delegata/.env   # or the path you passed to init --path
delegata run
```

If a run fails, `delegata status` shows the task as `blocked` (engine/API failure) or still `queued` (missing key / pre-flight), with the reason and the run log under `~/.delegata/runs/` (or `$DELEGATA_HOME/runs/` if you set the variable).

## Where things live

| Shipped with the package (checkout or wheel) | In `$DELEGATA_HOME` |
|---|---|
| Code, generic agents, skills, policies, evals | Your tasks, memory, runs, sessions, traces, drafts, logs, `memory_index.sqlite` |
| `projects/delegata.md` and an example `projects/registry.yaml` | Your registry and project notes. A same-named file overrides the example |
| | Extra agents, skills, or policy files. A same-named file overrides the shipped copy |

`delegata doctor` prints the active home and the last successful daemon cycle.

## Day to day

```bash
uv run delegata                  # talk to the clone
uv run delegata chat --resume
uv run delegata briefing
uv run delegata approve <task-id>
uv run delegata audit            # approval / rejection history
uv run delegata memory search "keyword"   # local FTS5 over memory/work/runs/sessions
uv run delegata memory reindex
uv run delegata run --task <task-id>
uv run delegata task done <task-id> --note "Looks good"
uv run delegata doctor
```

Ops tasks, and any task whose text matches an external-action keyword or a sandbox denied pattern, stay blocked until you approve them. The daemon skips those tasks. Approve and reject decisions (CLI, Telegram, and the clone) are appended to `$DELEGATA_HOME/approvals.jsonl` for audit. See [docs/daemon.md](docs/daemon.md) for launchd and systemd.

Local (`runtime: local`) runners always honour `allowed_runners` and `denied_patterns` in `policies/sandbox.yaml`. Set `mode: os` there for optional OS-level confinement (`sandbox-exec` on macOS, `bwrap` on Linux): writes only to the task repo and a temp dir, network off by default, scrubbed environment. Missing wrappers fail closed. Note: `mode: os` confines writes and network, not reads of `$HOME` / `~/.ssh` / `.env`. Details: [docs/architecture.md](docs/architecture.md#local-runner-sandbox-policiessandboxyaml).

## Telegram (phone)

Private long-polling bot for creating and managing tasks from text or English voice notes (local whisper.cpp). Setup and launchd: [docs/telegram.md](docs/telegram.md).

```bash
uv run delegata telegram setup --token '<token>' --allow <telegram-user-id>
uv run delegata telegram start
```

## Layout of the checkout

| Path | Purpose |
|---|---|
| `delegata/` | Python package and the Click CLI |
| `agents/` | Generic runtime profiles (not coding-assistant instructions) |
| `policies/` | Delegation rules, routing, sandbox, integrations |
| `skills/` | Playbooks the lead agent can load |
| `evals/` | Rubrics and golden cases (`suite: regression` gates CI offline; `suite: capability` is live + tracked only). See [docs/evals.md](docs/evals.md) |
| `examples/home/` | Files `delegata init` copies into the home |
| `docs/architecture.md` | How the pieces fit |
| `docs/evals.md` | Regression gate, live capability suite, cost cap, weekly workflow |
| `AGENTS.md` | Instructions for coding assistants |

## Task frontmatter

```yaml
---
id: 2026-01-01-example
title: Short title
type: code | knowledge | ops
status: inbox | queued | running | review | done | blocked
priority: low | normal | high
agent: code-default | research-default | ops-default
project: delegata
repo: /path/to/repo          # required for code; filled from the registry
approval: required | auto
created: 2026-01-01
depends_on: []
integrations: []             # optional, for example [slack-draft]
---
```

## Development

```bash
uv run ruff format --check .
uv run ruff check .
uv run python -m pytest --cov=delegata --cov-report=term --cov-report=json
uv run python scripts/check_coverage.py
bash scripts/smoke.sh
uv run delegata eval run --suite regression --json eval-results.json
uv run delegata policy validate
uv run python scripts/check_agents_md.py
bash scripts/gitleaks.sh
uv run basedpyright
bash scripts/wheel_smoke.sh
```

Install the local git hooks (gitleaks before commit, ruff and pytest before push, and no direct push to `main`):

```bash
bash scripts/install-git-hooks.sh
```

Coding assistants should follow [AGENTS.md](AGENTS.md). `CLAUDE.md` imports it. Copilot on github.com reads [.github/copilot-instructions.md](.github/copilot-instructions.md).

## License

Apache License, Version 2.0. See [LICENSE](LICENSE) and [NOTICE](NOTICE).
