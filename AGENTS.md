# AGENTS.md

Instructions for AI coding assistants (Cursor, GitHub Copilot, Google Antigravity, Claude Code and any other tool that reads AGENTS.md) working on this repository.
Humans should start with README.md. Detail lives in docs/architecture.md and docs/conventions.md; read them when a task touches those areas.

Note: the `agents/` directory holds Delegata's own runtime agent profiles. This file is about how *you* work on the code, not about those profiles.

## Project in one paragraph

Delegata is a local, markdown-first Python CLI. A lead agent (`agents/clone.md`) plans work and delegates to specialist agents chosen by `policies/routing.yaml`. Tasks are markdown files with YAML frontmatter that move through `inbox/` → `work/` → `runs/` inside the user's data directory, `$DELEGATA_HOME`. That directory sits outside this repo and holds all personal state and overrides; the repo ships only code, generic defaults and examples. Integration adapters only write drafts to `drafts/`; a human always sends. Approval gates are deterministic policy rules, never model judgement.

## Setup

- Requires [uv](https://docs.astral.sh/uv/). CI tests Python 3.12, 3.13, 3.14 and 3.15; the declared floor is in `pyproject.toml`.
- Install: `uv sync --group dev`
- First run: `uv run delegata init` creates `$DELEGATA_HOME` (default `~/.delegata`) from the shipped examples. Never point it inside the repo.
- Credentials are only needed to run real engines, never for tests: `uv run delegata config credentials set <KEY>` (keyring), or copy `.env.example` to `$DELEGATA_HOME/.env`.

## Commands (run from the repo root)

<!-- agents-md:commands:start -->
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
<!-- agents-md:commands:end -->

- Auto-fix formatting and lint: `uv run ruff format .` then `uv run ruff check --fix .`
- One test file or test: `uv run python -m pytest tests/test_policy.py -q` or `-k <name>`
- Types: `uv run basedpyright` runs in the CI `typecheck` job, which feeds the required `test` check. There is no baseline: the codebase has 0 errors, and CI fails on any type error. Fix errors rather than suppressing them; do not create a baseline (`--writebaseline`). If a suppression is truly needed, use a rule-scoped `# pyright: ignore[rule]` with an inline reason. basedpyright's warning-level rules are set to `hint` in `pyrightconfig.json`, so they do not fail CI.

## Architecture map

| Path | Role |
|---|---|
| `delegata/cli/` | Click CLI; `delegata/cli/main.py` registers commands, `delegata/cli/commands/` holds one module per command group |
| `delegata/telegram/` | Private Telegram bot (long polling, allow-list, local voice); config under `$DELEGATA_HOME` |
| `delegata/clone.py`, `delegata/clone_tools.py` | Lead-agent tool loop and its tools; policy is enforced inside tool handlers |
| `delegata/memory.py`, `delegata/memory_index.py` | Markdown memory files; local SQLite FTS5 search over memory/work/runs/sessions |
| `delegata/subagents.py` | Spawns isolated specialists (depth 1: workers never spawn workers) |
| `delegata/tasks.py`, `delegata/markdown.py` | Task file CRUD and frontmatter parsing |
| `delegata/run.py`, `delegata/daemon.py` | Task execution and the polling daemon |
| `delegata/policy.py`, `delegata/sandbox.py` | Approval inference, blocking rules, sandbox checks |
| `delegata/approvals.py` | Append-only approval/rejection audit log (`$DELEGATA_HOME/approvals.jsonl`); shared task fingerprint |
| `delegata/engines/` | Engine adapters (`delegata/engines/base.py` contract; claude, codex, gemini, local) and model selection |
| `delegata/notify.py` | Durable alert outbox for failed runs and waiting approvals; the Telegram bot (`delegata/telegram/alerts.py`) is the only sender |
| `delegata/integrations.py` | Draft-only adapters (write files under `drafts/`) |
| `delegata/eval.py`, `delegata/traces.py`, `delegata/improve.py` | Eval harness, span traces, gated improvement proposals |
| `delegata/config.py`, `delegata/paths.py` | Credentials (keyring → .env → env); `PATHS` resolves `$DELEGATA_HOME` state and shipped defaults (checkout or `delegata._data` in a wheel; overlay file wins) |
| `delegata/home.py` | `delegata init` scaffold for `$DELEGATA_HOME` |
| `policies/` | Routing, rules, sandbox and integration config (YAML); bundled into the wheel |
| `agents/`, `skills/`, `evals/` | Runtime agent profiles, playbooks, golden cases and rubrics; bundled into the wheel |
| `tests/` | pytest suite; `tests/conftest.py` provides isolated fixtures |

## Conventions

- Resolve every state or config path through `delegata/paths.py` (`PATHS` / `defaults_root()`); never hard-code repo-relative state paths. Wheel installs read shipped defaults from package data.
- Python 3.12+ syntax: builtin generics, `X | None`, dataclasses or TypedDict (`delegata/types.py`), `pathlib.Path`.
- Click for CLI; errors to stderr with a non-zero exit code. No new heavy dependencies without a stated reason; add them with `uv add` and commit `uv.lock`.
- Engines implement `BaseEngine` and return the documented result dict, including token and cost fields. Do not drop cost/token tracking.
- Keep the task-file frontmatter format and existing CLI commands backward compatible.
- Tests: use the `tmp_paths` fixture so nothing reads or writes a real `$DELEGATA_HOME` or the repo tree. Mock engines; never call a real model API in tests.

## Safety rules (do not weaken)

1. Adapters in `delegata/integrations.py` only write drafts. Never add code that sends messages, emails, PRs or other external actions.
2. Approval gates in `delegata/policy.py`, `delegata/run.py` and `delegata/daemon.py` must keep blocking approval-required tasks. Ops and local-runtime code tasks can never auto-complete.
3. Do not edit `policies/rules.yaml` or `policies/sandbox.yaml` to loosen rules unless the human explicitly asks in this session. The improver must never edit them.
4. Keep sandbox limits (allowed runners, denied patterns, max runtime) enforced before any subprocess starts. When `sandbox.mode: os`, wrap local runners in `sandbox-exec`/`bwrap` with a scrubbed env and fail closed if the wrapper is missing — never fall back to unconfined.
5. The generator never grades its own output; evals use a separate critic. Golden cases in `evals/golden/` are `suite: regression` (default, must stay green; gates CI via `uv run delegata eval run --suite regression`) or `suite: capability` (tracked only, never gating). Layers are `deterministic`, `critic` (regression: recorded reply replay; capability: live LLM vs hand-labelled `reference`), and `outcome` (offline code check in a throwaway temp/git worktree — see `docs/evals.md`). Weekly capability workflow in `.github/workflows/eval-capability.yml` keeps a `$0.50` cap and reports week-over-week `pass^k`. Case ids must be unique across all suites, so a capability case can graduate to regression by changing only `suite`. Never delete or weaken a regression case to make it pass. Do not mix capability work into the production critic enablement issue (#21).
6. Any change to the points above needs a test that proves the gate still holds.

## Never commit

- Secrets: `.env`, API keys, tokens, keyring exports.
- Runtime and personal state (memory, tasks, runs, sessions, traces, drafts, project registry, personal agents or policy overrides). It belongs in `$DELEGATA_HOME`, never in the repo.
- Absolute machine paths (for example `/Users/...` or `/home/...`), personal names, emails, employer or client material. Use the example files and placeholders instead.
- Local tool settings (`.vscode/`, `*.local.json`), caches, coverage output, `__pycache__/`.

## Definition of done

- Every command in the Commands block passes locally.
- New or changed behaviour has tests; safety-relevant changes have a test for the gate.
- `CHANGELOG.md` has an entry under Unreleased for user-visible changes.
- README, docs and this file are updated if commands, layout or behaviour changed.
- Commits are small with imperative messages; the PR description lists the commands you ran and their result.
