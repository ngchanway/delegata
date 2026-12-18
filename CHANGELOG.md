# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project uses [Semantic Versioning](https://semver.org/spec/v2.0.0.html)
for the 0.x line. The version is the `version` field in `pyproject.toml`.

## [Unreleased]

## [0.3.0] - 2026-12-18

### Added

- Local SQLite FTS5 memory search (#39). `delegata memory search "<query>"` and the
  read-only clone tool `search_memory` index `memory/`, `work/`, `runs/`, and session
  summaries under `$DELEGATA_HOME` (stdlib `sqlite3` only — no vector DB or embedding
  APIs). `delegata memory reindex` / `--rebuild` rebuilds on demand; missing or corrupt
  index files recover without crashing. Confidential tasks and sensitive terms match the
  Telegram redactor (fail-closed: excluded from the index and from returned snippets).
  Malformed FTS5 queries return a clean error. See `docs/architecture.md`.
- Evals outcome grader and expanded capability suite (#37). Golden cases gain
  `layer: outcome`: a deterministic, offline, $0 grader that materialises fixture
  files into a throwaway temp dir (optional git repo / worktree), runs a declared
  check command with timeout + process-group cleanup + scrubbed env (1 MiB stdout /
  stderr cap; sandbox denied-pattern gate; timeout capped at 300s), and asserts
  exit code / stdout / expected files. Invalid specs, non-zero exits, and timeouts
  fail closed; temp dirs are always cleaned up; the real working tree is never
  modified. Capability suite grows to 15 cases (critic + outcome) covering
  approval gates, sandbox denies, spend cap, routing triage, drafts-only adapters,
  depth-1 spawn limits, and confinement scrubbing — synthetic fixtures only.
  Suite-level `pass^1` is mean per-case `pass_rate` (distinct from `pass@k`);
  skipped critic cases are counted separately from failures. Weekly capability
  workflow reports week-over-week `pass^1` / `pass^k` deltas (graceful with no
  prior baseline; iterates prior runs for an artefact; summary falls back to bare
  `python3`) via `scripts/format_capability_summary.py`, keeping the `$0.50` cost
  cap. See `docs/evals.md`.
- Cost and observability (#36): Anthropic prompt caching (`cache_control: ephemeral`) on the
  clone's stable system prompt block and tool definitions; `Span` records
  `cache_creation_input_tokens` / `cache_read_input_tokens` (default 0 for old JSONL); cost math
  bills cache write at 1.25× and cache read at 0.1× base input price without double-counting
  uncached input. Daemon fail-closed `max_daily_cost_usd` in `policies/rules.yaml` (UTC calendar
  day; every `run_task` writes a `run` span so task spend counts; corrupt traces, invalid caps, or
  a broken `rules.yaml` block new runs). `delegata traces export --otlp-json` emits OTLP JSON
  (`resourceSpans`) mapped to OpenTelemetry GenAI attributes with no collector or OpenTelemetry
  SDK dependency; `execute_tool` spans are INTERNAL without duplicated usage tokens. See
  `docs/daemon.md`.
- Installable wheel and PyPI Trusted Publishing (#34). Default assets (`agents/`, `policies/`,
  `skills/`, `evals/`, `projects/`, `examples/`, `.env.example`) ship as package data under
  `delegata._data` and resolve via `importlib.resources` when there is no source checkout, so
  `uv tool install delegata` works outside a git tree. CI gains a `wheel-smoke` job; release tags
  publish sdist + wheel to PyPI over OIDC (`environment: pypi`, no stored token). Version stays
  `0.2.0` in this change; first PyPI upload is expected with `v0.3.0`. See `RELEASING.md`.
- Opt-in OS-level sandbox for local runners (`sandbox.mode: os` in `policies/sandbox.yaml`,
  default `none`). On macOS wraps the runner in `sandbox-exec` (Seatbelt); on Linux in `bwrap`.
  Writes are limited to the task repo and a dedicated temp directory, network is off unless
  `allow_network: true`, and the subprocess environment is scrubbed of secrets. Invalid policy
  or a missing wrapper fails closed (never unconfined). `delegata doctor` and
  `delegata policy validate` report/check the setting. See `docs/architecture.md`. (Issue #35)

### Fixed

- Memory FTS5 review follow-ups (#39 / PR #46): unique per-call temp files for concurrent
  `rebuild_index()`; skip sensitive titles/filenames before indexing; refuse state dirs that
  symlink outside `$DELEGATA_HOME`; encode SQLite URIs via `Path.as_uri()` so `#`/`?`/`%` in
  home work; cap `search_memory` clone-tool limit and hit text length.
- OS sandbox hardening on #35 / PR #44: empty, comment-only, or `mode: null` `sandbox.yaml`
  files fail closed when present; `bwrap` gains `--unshare-pid` / `--unshare-ipc` and a `--`
  separator before the runner argv; local runners start in a new process group and are
  group-killed on timeout/cancel; Seatbelt allows writes to `/dev/null`, `/dev/zero`, and
  `/dev/tty`; docs state plainly that `mode: os` does not confine reads of `$HOME` / secrets.

### Changed

- Telegram bot hardening before multi-user use (#13): `load_state()` prunes malformed or legacy
  pending confirms and unscoped string-only callback tokens in memory (without writing from
  read-only paths); callback tokens and high-risk Confirm pending records are scoped to chat/user;
  tokens carry a creation timestamp with a 24-hour TTL, are reused only for the same scope while
  unexpired, and are capped (500 newest); sensitive-term redaction caches registry/work-file stats
  with a 60-second safety net. See `docs/telegram.md`.
- `RELEASING.md` documents PyPI Trusted Publisher setup (`ngchanway/delegata`, workflow
  `release.yml`, environment `pypi`) and replaces the earlier “PyPI is not yet supported” note.
- README quick start features `uv tool install delegata` (and the git URL until v0.3.0 is on PyPI).
- Upgrade `anthropic` from 2.17.0 to 2.20.0, `openai` from 3.63.0 to 3.66.0,
  `google-genai` from 3.7.0 to 3.9.0, and `ruff` from 0.17.6 to 0.17.7 (#47).

## [0.2.0] - 2026-12-17

### Added

- Automated GitHub Release workflow (`.github/workflows/release.yml`) on `v*` tags: validates the tag against `pyproject.toml`, extracts the matching `CHANGELOG.md` section via `scripts/extract_release_notes.py`, verifies `uv build`, and publishes a GitHub Release (prerelease tags marked automatically). No PyPI publish during 0.x.
- `delegata --version` via Click's version option (package metadata); the bug issue template asks for that output.
- Adversarial review checklist in `.github/pull_request_template.md`, and Development checks in `README.md` / the PR template synced with CI (`basedpyright`, eval regression).
- Production Layer B LLM critic (#21). `policies/rules.yaml` gains a `critic:`
  block (`mode: off|unreviewed|always`, `max_daily_usd`, `timeout_seconds`;
  default `unreviewed` runs the critic only when a task would otherwise skip
  human review). Engine and model are pinned in `agents/critic.md`
  (`gemini` / `gemini-3.1-flash-lite`) via `CriticSpec` / `resolve_critic_spec()`.
  Tasks that need Layer B stay in `review` until the critic passes; failures,
  timeouts, daily-cap hits, missing complete functions, and malformed JSON
  (including `"pass": "false"`) fail closed to human review
  (`error_class: critic_unavailable`). Daemon `auto_done_sweep` never promotes
  a task that still requires a critic pass. Confidential tasks redact critic
  feedback in spans and retry notes.
- Append-only approval audit trail (#23). Every CLI, Telegram, and clone approve/reject records decision (`approved`/`rejected`), actor (OS user or `telegram:<id>`), timezone-aware UTC timestamp, channel, task id, and the canonical task fingerprint (shared with Telegram Confirm) into `$DELEGATA_HOME/approvals.jsonl` (mode `0600`, metadata only — no task bodies or secrets; confidential tasks omit reasons). Inspect with `delegata audit [--limit N] [--task-id ID] [--json]`; morning briefing (`delegata briefing` and Telegram `/briefing`) summarises recent decisions.
- Live capability eval suite with a hard USD cost guardrail (completes #10). Capability golden cases (`suite: capability`) carry hand-labelled `reference` answers; `delegata eval run --suite capability` grades them with a live LLM critic (default Gemini `gemini-3.1-flash-lite`, overridable via `--engine` / `--model` or `DELEGATA_EVAL_ENGINE` / `DELEGATA_EVAL_MODEL`). Multi-trial runs default to `k=3` (`--trials`) and report per-case trial outcomes plus `pass_rate`, `pass_at_k`, and `pass_all_k` / `pass^k`. `--max-cost-usd` (default `0.50`) tracks spend from actual token usage and registry prices and stops before starting a call once the cap is reached; JSON records exact spend, tokens, and `budget_hit`. A separate non-blocking workflow (`.github/workflows/eval-capability.yml`) runs weekly and on `workflow_dispatch`, writes `$GITHUB_STEP_SUMMARY`, uploads the JSON artefact, and skips cleanly on schedule when `GEMINI_API_KEY` is missing. Offline `--suite regression` stays $0 and unaffected. See `docs/evals.md`.
- Approval reminder and timeout policy (part of #11, second of two changes). Queued `approval: required` tasks get one reminder after 4 hours and time out after 24 hours by default (`approval.reminder_after_hours` / `timeout_after_hours` / `timeout_fallback` in `policies/rules.yaml`; `delegata policy validate` checks them). Timeout is fail-closed: `timeout_fallback` must be `stay_blocked`, the task becomes `status: blocked` with `approval: required` and sticky `gated`, and a later Retry/reopen starts a new approval episode rather than running. Reminder and timeout each queue one alert per episode (`approval_reminder` / `approval_timeout`); Telegram renders reminders with Approve/Reject and redacts confidential tasks fully. See `docs/notifications.md`.
- Alerts for failed runs and waiting approvals (part of #11, first of two changes). Run failures (all four failure paths in `run.py`) and tasks newly waiting for approval (noticed by the daemon) are recorded in a durable outbox, `$DELEGATA_HOME/notifications/outbox.json`. The Telegram bot's 60-second tick sends them to the allow-listed private chats only, as one digest per tick, at most one message a second per chat, honouring Telegram's `retry_after`. Failures back off 1, 5, then 30 minutes and move to a dead list after 5 attempts; each dead alert queues a `notifier_failed` alert. Alerts ignore quiet hours, approval alerts carry the existing Approve/Reject buttons (high-risk tasks still need Confirm), key-like strings, bearer/basic values and URL credentials are scrubbed before anything is stored, and confidential tasks get a generic message. The daemon only records events: it never sends and never reads the bot token. `delegata doctor` has a Notifications section, and the briefings add an `Alerts failing` line when delivery is broken. `daemon-status.json` now has `ok: false` and a `failed` count when a cycle had a failed run. See `docs/notifications.md`.
- Offline eval regression gate (part of #10). Golden cases in `evals/golden/` now carry `suite: regression` (the default, must stay green) or `suite: capability` (tracked, never gating). The regression suite grows from 2 to 16 cases: every Layer A branch with both passing and failing examples, plus critic replay cases that run `evaluate_with_critic` against recorded replies (pass, fenced pass, fail and non-JSON). `delegata eval run --suite regression|capability|golden --json <file>` writes per-case results and the pass rate, and exits 1 on any regression failure. CI runs it in the `tests` job and uploads `eval-results.json` as an artefact, so a regression fails the required `test` check. Runs are fully offline and cost nothing. The live capability job is not part of this change.

### Changed

- Layer B critic hardening (PR #31 review): blocking SDK calls are offloaded with
  `asyncio.to_thread` and HTTP timeouts so critic timeouts actually fire;
  `apply_critic_outcome` re-reads under `task_lock` and never overwrites a human
  Reject; daemon/spawn coordinate via pending→grading claims; daily spend ledger
  fails closed on corrupt JSON with flock + atomic writes and reserve/settle;
  integrations are deferred while `critic_verdict` is `pending`; daemon passes
  empty summaries through to Layer A and isolates per-task critic errors;
  `reject_task` / `reopen_task` clear stale `critic_verdict`; score parsing
  rejects bool/NaN/±inf. Interrupted or failed critic calls after a `grading`
  claim reset to `unavailable` (never stuck); the daemon reclaims stale
  `grading` claims older than `max(2 * timeout_seconds, 120)`.
- `RELEASING.md` documents the automated tag-triggered GitHub Release workflow and states that 0.x ships via GitHub Releases only (no PyPI) because the CLI runs from a git checkout.
- `delegata eval run` now defaults to `--suite regression` (`--suite golden` still runs every case), and an unparseable or malformed golden file, or a duplicate case id, now fails the run instead of being skipped silently. `expect_error_class: null` is now enforced. With `--json`, a malformed run still writes the file, with `status: invalid` and the error, so the CI artefact keeps the reason. Case ids must be unique across all suites.
- CI now runs basedpyright (added to the dev dependencies) in a `typecheck` job that feeds the required `test` check. Existing type errors are recorded in `.basedpyright/baseline.json` (78 errors), so new type errors fail CI. basedpyright's warning-level rules are set to `hint` in `pyrightconfig.json` so warnings neither fail CI nor enter the baseline. `pyrightconfig.json` is now the only type-checker config; the duplicate `[tool.pyright]` section was removed from `pyproject.toml`.
- Type fixes: `Paths` now declares and explicitly assigns its directory attributes (previously set with `setattr` in a loop), and bare `dict`, `list`, `Callable` and `Pattern` annotations now have type arguments. No behaviour change.
- CI runs the test gate on Python 3.12, 3.13, 3.14 and 3.15. 3.15 is non-blocking until `cffi` and `pydantic-core` publish cp315 wheels. A final `test` job reports success when the required matrix legs and the secret scan have passed.
- Ruff `target-version` is now `py312`, matching the new Python floor.
- Upgrade `anthropic` from 2.12.0 to 2.17.0 and `openai` from 3.57.0 to 3.63.0. `httpx` stays at 0.28.1, the newest release that satisfies `python-telegram-bot` 22.8 (`httpx>=0.27,<0.29`). Dependabot is set to ignore `httpx` 0.29 and above until `python-telegram-bot` allows it, so a grouped upgrade cannot downgrade telegram the way #1 did.
- Type fixes in production code, shrinking the basedpyright baseline from 78 to 55 errors (the rest are in `tests/`): typed frontmatter coercion in `runlogs.py` (malformed numeric values still raise, and `runtime` is now stored as a string), keyring availability narrowing and `validate_key_format` returning `bool | None` in `config.py`, a typed `ENGINE_INFO` in the engines CLI, `inspect.isawaitable` in the clone tool dispatcher, `BaseRetryEngine` declared abstract, and `CodexEngine._get_api_key` annotated `str | None` like its base class.
- Type fixes in `tests/` clear the last 55 basedpyright errors, so the baseline (`.basedpyright/baseline.json`) is removed and the `typecheck` job now fails on any type error. Tests narrow optional lookups with a `require()` helper in `tests/conftest.py` or `assert ... is not None`, build OpenAI errors as real `APIStatusError`s instead of assigning `status_code`, and use the declared `Literal` types for tiers, statuses and config sources. One rule-scoped `# pyright: ignore` remains, on the test that deliberately writes to a frozen dataclass.
- `policies/delegation.md` now says a notice to the owner's own allow-listed private Telegram chat is not an external message and needs no approval. Anything sent to anyone else still does.

### Removed

- Support for Python 3.10 and 3.11. The project now requires Python 3.12 or newer (`requires-python` in `pyproject.toml`).

### Fixed

- Rejecting a task withdraws a prior Approve. `approve_task()` sets a sticky `gated: true` when clearing `approval: required`, and `reject_task()` restores `approval: required` when the task is already required, marked `gated`, or still policy-gated (`infer_approval`). That covers explicit frontmatter gates (for example a `knowledge` task with `approval: required` and no external-action keywords) as well as ops/keyword/sandbox gates, so Approve → Reject → Retry cannot run without a fresh approval or skip a new `approval_waiting` alert. Genuinely `auto` tasks stay `auto`. Older task files without `gated` still parse (`gated` defaults to false). (Issue #13 live Telegram finding.)
- The Telegram bot no longer loses messages when a send fails. `scheduled_messages()` used to clear held replies and mark the day's briefing as sent before sending, so one failed send dropped them silently. It now only reads; `settle_scheduled()` removes a held reply, or marks the briefing sent, after a successful send. A held reply that fails five ticks in a row is dropped and reported as a `notifier_failed` alert.
- The daemon no longer discards the results of the runs it starts, and `daemon-status.json` no longer reports `ok: true` for a cycle in which every run failed.
- `ClaudeEngine` no longer passes `temperature` to `client.messages.stream()`. The `anthropic` SDK no longer accepts that argument, so every Claude run through the engine failed with a `TypeError`; the mocked tests did not catch it, and a new test now checks the call against the real SDK signature.

## [0.1.0] - 2026-12-04

This release restructures the orchestrator, renames the `antigravity` engine to
`gemini`, and ships the L1–L3 readiness track (review workflow, tool-capable
execution, scheduler daemon).

### Breaking changes

- **Engine rename: `antigravity` → `gemini`.** The deprecated `antigravity`
  alias has been removed; `get_engine("antigravity")` and
  `engine: antigravity` in agent profiles now raise `Unknown engine`.
  Update agent profiles and `DELEGATA_ENGINE_PREFERENCE` to use `gemini`.
  The `ANTIGRAVITY_API_KEY` environment variable still works as a fallback
  for `GEMINI_API_KEY`, but new setups should use `GEMINI_API_KEY`.
- **CLI restructure.** `delegata/cli.py` is now the `delegata/cli/` package.
  Command surface changes:
  - `delegata config set|get|list|delete|validate` moved under
    `delegata config credentials set|get|list|delete|validate`.
  - Engine preferences live under `delegata config engines show|set|reset`.
  - `delegata engines cost-analysis` shows per-model cost comparison.
- **Agent runtime semantics.** `runtime:` in agent profiles now defaults to
  `advisory` (text-only LLM call). Only profiles that declare `runtime: local`
  get the tool-capable execution backend that runs a CLI agent inside
  `task.repo`. Review your agent profiles: advisory agents that previously
  said `runtime: local` were migrated.
- **`delegata run` exit codes.** `1` = blocked by policy/lock, `2` = engine
  error. Re-running a task in `review`/`done` requires `--force`.

### Added

- **Review workflow CLI:** `delegata task done <id> [--note]`,
  `delegata task reject <id> --reason`, `delegata task reopen <id>` — full
  task lifecycle without editing YAML by hand.
- **Policy as data:** `policies/rules.yaml` drives type inference, approval,
  and post-run status; `delegata policy validate` checks it against the
  delegation-policy invariants (ops output is never auto-done).
- **Project registry:** `projects/registry.yaml` maps project tags and
  aliases to repos and default agents; capture/triage fill `repo`
  automatically. Inspect with `delegata projects list|validate`.
- **Tool-capable execution (L2):** profiles with `runtime: local` run a local
  agent CLI (default `cursor-agent`, configurable via `DELEGATA_LOCAL_RUNNER`)
  inside the task repo, under `policies/sandbox.yaml` constraints (allowed
  runners, denied patterns, max runtime). Changed files are recorded in the
  run log.
- **Run locks and retry:** per-task file locks prevent concurrent runs;
  transient engine errors are retried once at the orchestrator level.
- **Scheduler daemon (L3):** `delegata daemon start [--interval 5m]
  [--max-concurrent N]` drains the queue unattended, skipping tasks that
  need approval, and auto-completes review tasks matching the `auto_done`
  rules in `policies/rules.yaml` (never ops, never local-runtime code).
- **Integration adapters (L3):** draft-only `slack-draft`, `email-draft`, and
  `github-draft` adapters, declared per task via `integrations:` frontmatter.
  Disabled by default in `policies/integrations.yaml`; they run only for
  approval-cleared tasks and write drafts under `drafts/` for a human to send.
  Adapter invocations are audited in the run log.
- **Observability:** `delegata stats` (status counts, cost, success rate),
  `delegata runs list [--task] [--status]`, `delegata briefing` (morning
  summary), and `delegata doctor` (config/consistency checks).
- **Test suite:** ~215 tests with per-module coverage gates
  (`scripts/check_coverage.py`) and a CI workflow.
- Opt-in live model smoke tests (`tests/integration/test_live_models.py`, marker `live`, requires `DELEGATA_LIVE_MODEL_SMOKE=1` plus provider keys). Deselected by default so normal pytest/CI never hit provider APIs. See docs/conventions.md.
- Telegram bot (Phase 1): `delegata telegram setup` and `delegata telegram start` for private long polling, allow-listed user IDs, inline approve/reject/retry with double confirmation for high-risk tasks, confidential-project redaction, configurable daily briefing and quiet hours (defaults Asia/Singapore), and local English voice transcription via whisper.cpp. See [docs/telegram.md](docs/telegram.md) and `examples/launchd/com.delegata.telegram.plist`.
- `$DELEGATA_HOME` (default `~/.delegata`) for personal state. Precedence is the `DELEGATA_HOME` environment variable, then `home:` in `$XDG_CONFIG_HOME/delegata/config.yaml`, then `~/.delegata`. `delegata init` scaffolds it from the shipped examples. A same-named file in the home overrides the repo default for agents, skills, policies, evals, and projects.
- `AGENTS.md`, `CLAUDE.md`, and `.github/copilot-instructions.md`, checked in CI by `scripts/check_agents_md.py`.
- Apache-2.0 `LICENSE` and `NOTICE`.
- GitHub Actions pinned by commit SHA, with least-privilege permissions, concurrency, and a job timeout. Dependabot for uv and GitHub Actions. A pull request template and `.gitattributes`.
- gitleaks in CI, plus `scripts/hooks/pre-commit` and `scripts/hooks/pre-push` (install with `scripts/install-git-hooks.sh`).
- launchd and systemd examples for the polling daemon, a size cap on the daemon log, and a last-cycle stamp that `delegata doctor` reports.
- `docs/architecture.md` and `docs/conventions.md`.

### Changed

- README prerequisites no longer say the repository is private or that cloning needs access. The quick start clones the public repo at `https://github.com/ngchanway/delegata.git`.
- Install the staged public-release files: `SECURITY.md` and `CONTRIBUTING.md` at the repository root, issue templates in `.github/ISSUE_TEMPLATE/`. Remove `docs/public-release/`.
- Example healthcare routing keywords use a generic "national health records" term in place of a country-specific system name.
- Example and documentation wording is country-neutral: Country A/B, data-protection, and health ministry replace Singapore/Malaysia, PDPA, and MOH. Routing keywords, capture examples, and sample tests stay consistent.
- `scripts/hooks/pre-push` describes itself as a local stand-in for, and complement to, a branch ruleset, not a private-repo stand-in.
- `.gitignore` also ignores `*.sqlite`, `*.sqlite3`, and `*.db`.
- Default model aliases refreshed to current first-party IDs and prices (`models.py` is the source of truth): Claude `opus`/`sonnet`/`haiku` → `claude-opus-5-5` / `claude-sonnet-5-5` / `claude-haiku-5-5`; Gemini → `gemini-4-hydrogen` / `gemini-3.8-flash` / `gemini-3.5-flash-lite` (unknown-model fallback `gemini-3.8-flash`); Codex → `gpt-6.2-sol` / `gpt-6.1-terra` / `gpt-6-luna`. Retired IDs stay in the registry with corrected prices and empty aliases for old run-log costing. `delegata engines` model/cost lines are derived from the registry. Agent profiles: `sow-generator` uses `sonnet`, `security-auditor` uses `opus`. Gemini `gemini-3.8-flash` registry price is the post-promo standard ($1.50/$7.50); promo $0.75/$3.75 ends 31 Dec 2026. Cost-based engine order now prefers Codex over Gemini for the balanced default.
- README quick start: prerequisites include `git`; doctor expectation before a key is set; credential setup via interactive prompt, `export`, or the home `.env`; troubleshooting for blocked/queued after a failed run.
- Personal state (memory, tasks, runs, sessions, traces, drafts, logs) is read from `$DELEGATA_HOME`, not from the checkout.
- Shipped examples use placeholder names such as `example-org`. Credentials load from the home `.env`.
- Ops tasks cannot be auto-approved or auto-completed by a policy overlay. Built-in sandbox denied patterns cannot be removed by an overlay.
- Tests isolate `DELEGATA_HOME` and do not write trace files into the checkout.

### Removed

- Generated assistant context (`.cursorrules`, `.ai-instructions`, `.ai/`, `scripts/generate-context.py`, and the verify-context workflow), replaced by `AGENTS.md`.
- The two implementation-summary notes. Their design notes live in `docs/architecture.md`. The user-facing history is this file.

### Fixed

- `delegata status` shows a short `last_error` (ERROR column) for `blocked` and `queued` tasks, matching the README claim that failed/pre-flight runs surface their reason. Uses the existing frontmatter field; no new storage schema.
- `delegata briefing` prints the full blocked-task reason instead of hard-truncating at 70 characters.
- `delegata doctor` warns on blocked tasks with id and reason (warn-only; does not change exit-code semantics). Stuck-running-without-lock remains a failing check.
- Gemini clone tool-calling: preserve opaque `thought_signature` values from each response Part (function_call and text) through session JSON (base64) and put them back unchanged on the rebuilt Part. Fixes 400 `Function call is missing a thought_signature` on the next turn after a tool call. Old sessions without signatures still load locally (they may still 400 at the API).
- Gemini message rebuild: warn (without logging signature bytes) when a stored `thought_signature` is malformed; split mixed `tool_result` + text into separate user Contents so Gemini does not reject the turn; resolve `function_response.name` from the matching `tool_use` id when a `tool_result` lacks `name`.
- Fresh-install run path: do not mark a task `running` until the engine key check passes; pre-flight/config failures leave the task `queued`, engine failures set `blocked`. `delegata doctor` flags tasks stuck in `running` with no active lock. Missing keys print a short message (correct key name and `delegata config credentials set …`), not a traceback. Credential lookup is cached once per engine instance for preflight, run, and orchestrator retry. Run/dry-run headers show the resolved model id for the selected engine. `config credentials set` without a TTY fails clearly (suggesting `export` or `$DELEGATA_HOME/.env`) instead of GetPassWarning/Aborted. Failed runs print a one-line error reason next to the log path. Task ids and `created`/`captured` dates use the local calendar date.
- README quick start: do not `cp` into `"$DELEGATA_HOME/.env"` when the variable is unset (init already creates `~/.delegata/.env`); note that `delegata doctor` exits 1 before a key is set; mention putting `uv` on `PATH` after the official installer.

### Security

- Dependency updates on 4 December 2026: `pyasn1` 0.6.3 to 0.6.5, `urllib3` 2.7.0 to 2.8.0, `certifi` 2026.5.20 to 2026.10.18, `anyio` 4.13.0 to 4.14.2, and `cryptography` 48.0.0 to 50.0.0.

### Migration guide

1. Replace `engine: antigravity` with `engine: gemini` in agent profiles.
2. Replace `antigravity` with `gemini` in `DELEGATA_ENGINE_PREFERENCE` /
   `DELEGATA_ENGINE_EXCLUDE` and any saved engine-preference config.
3. Move credential commands: `delegata config set KEY` →
   `delegata config credentials set KEY`.
4. Audit agent profiles: set `runtime: local` only for agents that should
   execute tools in a repo; everything else should be `runtime: advisory`.
5. Optionally store your key under `GEMINI_API_KEY` (the old
   `ANTIGRAVITY_API_KEY` is still read as a fallback).

[Unreleased]: https://github.com/ngchanway/delegata/compare/v0.3.0...HEAD
[0.3.0]: https://github.com/ngchanway/delegata/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/ngchanway/delegata/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/ngchanway/delegata/releases/tag/v0.1.0
