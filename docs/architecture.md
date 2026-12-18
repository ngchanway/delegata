# Architecture

Delegata is a local, markdown-first Python CLI. A lead agent plans work and delegates to specialist agents. Tasks are markdown files with YAML frontmatter. Integration adapters only write drafts. Approval gates are deterministic policy checks.

## Two roots

| Root | What it holds |
|---|---|
| Shipped defaults | Code plus generic agent profiles, skills, policies, evals, and example projects. In a source checkout these live next to the package; in a wheel they are packaged under `delegata._data` and resolved via `importlib.resources` |
| `$DELEGATA_HOME` (default `~/.delegata`) | Personal state and overrides |

Home is chosen in this order: the `DELEGATA_HOME` environment variable, then `home:` in `$XDG_CONFIG_HOME/delegata/config.yaml` (`XDG_CONFIG_HOME` defaults to `~/.config`), then `~/.delegata`. `delegata init` creates the directory from the shipped examples. Do not point it inside the checkout (or the packaged defaults tree).

**State (home only):** `inbox/`, `work/`, `runs/`, `sessions/`, `traces/`, `drafts/`, `memory/`, `improvements/`, `logs/`, `approvals.jsonl` (append-only approve/reject audit), `notifications/` (alert outbox), `memory_index.sqlite` (local FTS5 search index), and `.env`.

**Layered (shipped default, home file wins):** `agents/`, `skills/`, `policies/`, `evals/`, `projects/`. A same-named relative path in home replaces the shipped file. Extra files in home are added. `delegata/paths.py` (`PATHS` / `defaults_root()`) is the only place that resolves these paths.

Safety invariants are hard-coded. An overlay cannot make ops tasks auto-approved, mark ops output done, or remove the built-in sandbox denied patterns. The improver cannot write `policies/rules.yaml` or `policies/sandbox.yaml`.

Credentials resolve keyring, then `$DELEGATA_HOME/.env`, then the shell environment.

## System Design

**Delegata** = Markdown task orchestrator routing work to AI agents via pluggable engines

```
┌──────────┐    ┌──────────┐    ┌──────────┐    ┌──────────┐
│  inbox/  │ -> │  work/   │ -> │ Backend  │ -> │  runs/   │
│ captures │    │ w/ agent │    │ executor │    │  logs    │
└──────────┘    └──────────┘    └──────────┘    └──────────┘
                     ↓                ↑
                ┌─────────┐     ┌─────────┐
                │ Policy  │     │ Agents  │
                │ (YAML)  │     │profiles │
                └─────────┘     └─────────┘
```

## Core Components

### 1. Task Management (`delegata/tasks.py`)
- **capture_to_inbox()** - Create markdown files from text; resolve project tags via registry
- **triage_inbox()** - Infer type/agent/approval, fill `repo` from registry, move to work/
- **find_next_queued_task()** - Dependency-aware queue (priority: high > normal > low)
- **approve_task()** - Override approval gate (`approval` → `auto`; sets sticky `gated: true` when leaving `required`); appends a metadata-only audit record via `delegata/approvals.py`
- **complete_task() / reject_task() / reopen_task()** - Review workflow (CLI: `delegata task done|reject|reopen`). `reject_task()` restores `approval: required` when the task is already required, marked `gated`, or still policy-gated, so a later reopen cannot run a previously gated task without a fresh Approve. Reject also appends an audit record (reason omitted when the task is confidential).

### 2. Execution (`delegata/run.py`)
- **prepare_run()** - Resolve task, agent, prompt, engine selection into a `RunContext`
- **run_task()** - Acquire per-task lock (`delegata/locks.py`), dispatch to backend, retry transient errors once, log result; returns a `RunResult`
- **resolve_backend()** - `runtime: local` profiles → `LocalAgentEngine`; otherwise the selected LLM engine
- **write_run_log()** - Markdown log with frontmatter (tokens, cost, duration, files changed)
- Status transitions: queued → running → review/done/blocked

### 3. Agent Profiles (`delegata/agents.py`)
- **load_agent_profile()** - Parse markdown sections
- **resolve_cwd()** - Interpolate ${task.repo}, ${DELEGATA_ROOT}
- **default_agent_for_type() / infer_agent_from_context()** - Data-driven via `policies/routing.yaml`

### 4. Policy System (`delegata/policy.py` + `policies/rules.yaml`)
- **infer_type_from_text()** - Keyword rules from `rules.yaml`
- **infer_approval()** - Auto vs required (ops, external-action keywords, sandbox denied patterns)
- **task_blocked_by_policy()** - Check approval, repo, dependencies (`delegata/deps.py`)
- **status_after_success() / matches_auto_done()** - Post-run status and daemon auto-done rules
- **critic_policy() / layer_b_required()** - Layer B critic mode (`off` / `unreviewed` / `always`), daily USD cap, and timeout from `critic:` in `rules.yaml`
- **daemon_spend_policy()** - Optional `max_daily_cost_usd` (UTC-day daemon spend cap; null disables)
- **approval_waiting_policy()** - Reminder/timeout durations and fail-closed fallback (`stay_blocked`) for queued approvals
- **validate_policy_rules()** - CLI: `delegata policy validate`

### 5. Engines (`delegata/engines/`)
- **BaseEngine / BaseRetryEngine** - Abstract interface with async run(); shared retry classification in `retry.py`
- **ClaudeEngine** - Anthropic API + Bedrock
- **GeminiEngine** - Google Gemini API (formerly AntigravityEngine)
- **CodexEngine** - OpenAI API
- **LocalAgentEngine** (`local.py`) - Tool-capable backend: launches a CLI agent (default `cursor-agent`) in the task repo under `policies/sandbox.yaml` constraints (allowlist/denylist always; optional `mode: os` OS wrapper)
- **selector.py / models.py** - Smart engine + model selection by availability, complexity, cost
- **constants.py** - Canonical engine names (`claude`, `gemini`, `codex`) and aliases

### 6. Autonomy (`delegata/daemon.py`, `delegata/integrations.py`)
- **Daemon** - Polls the queue, runs approval-cleared tasks, sweeps qualifying review tasks to done (never ops, never local-runtime code); optional fail-closed `max_daily_cost_usd` from traces (UTC day)
- **Integration adapters** - Draft-only slack/email/github adapters, gated by `policies/integrations.yaml` and task approval; drafts land in `drafts/`

### 7. Evals (`delegata/eval.py`, `evals/`)
- **Regression suite** — offline replay of golden cases; gates CI at $0 (`delegata eval run --suite regression`).
- **Production Layer B critic** — after Layer A passes, an isolated critic (`agents/critic.md`, pinned Gemini `gemini-3.1-flash-lite`) grades worker output when `critic.mode` requires it; fail-closed to human `review`.
- **Capability suite** — live LLM critic vs hand-labelled references plus offline `layer: outcome` checks; multi-trial (`pass@k` / `pass^k`) with a hard USD cost cap and week-over-week `pass^k` in the weekly summary; weekly non-blocking workflow. Details: [evals.md](evals.md).

### 8. CLI (`delegata/cli/`)
- `main.py` registers commands from `commands/` modules: init, chat, tasks, run, plan, agents, engines, config, policy, projects, doctor, observe (stats/runs/briefing/audit), memory (`search` / `reindex`), daemon, telegram, eval, traces (`list` / `show` / `export --otlp-json`), improve
- **`delegata/traces.py`** — JSONL `Span` records (tokens, cache tokens, cost); optional OTLP JSON export using GenAI semantic conventions (`gen_ai.*`), stdlib only
- **`delegata/memory_index.py`** — stdlib SQLite FTS5 index over `memory/`, `work/`, `runs/`, and session summaries (`$DELEGATA_HOME/memory_index.sqlite`); confidential content matches the Telegram redactor (excluded fail-closed); CLI `delegata memory search|reindex` and clone tool `search_memory`

### 9. Telegram (`delegata/telegram/`)
- Long-polling bot (`delegata telegram start`); token and allow-list in `$DELEGATA_HOME`. Task actions call the same `tasks.py` / `policy.py` paths as the CLI. Approve/reject pass `telegram:<user_id>` into the shared audit log.

### 9b. Approval audit (`delegata/approvals.py`)
- Append-only `$DELEGATA_HOME/approvals.jsonl` records who approved or rejected, when (UTC), channel (`cli` / `telegram` / `clone`), task id, and the canonical task fingerprint (same hash Telegram uses for Confirm). No task bodies or secrets. CLI: `delegata audit`; briefing includes a short recent-decisions summary.

## Data Flow

### Task Creation
```
Text input → capture_to_inbox()  # under $DELEGATA_HOME
  ↓ (creates inbox/{slug}.md, resolves project tag)
triage_inbox()
  ↓ (infers type, agent, approval; fills repo from registry)
work/{id}.md (status: queued)
```

### Task Execution
```
prepare_run() → policy check + smart engine/model selection
  ↓ (deps done, approval auto, lock acquired)
resolve_backend() → LLM engine or LocalAgentEngine
  ↓ (async call; one orchestrator-level retry on transient errors)
EngineResult → write_run_log() + update task status
  ↓ (integrations dispatched for approval-cleared tasks)
runs/{id}-{timestamp}.md (tokens, cost, files changed)
work/{id}.md (status: review/done/blocked)
```

## Engine Interface

All engines implement:
```python
async def run(
    task: TaskFile,
    profile: AgentProfile,
    prompt: str,
) -> EngineResult
```

**EngineResult** keys:
- status: "completed" | "error" | "startup_error"
- summary: Agent output
- error: Error message if failed
- runId, agentId: Identifiers
- tokens_input, tokens_output, tokens_total: Usage
- cost_usd: Calculated cost
- model: Model ID used
- files_changed: Repo files touched (local backend only)

## Configuration Points

### Task Routing (`policies/routing.yaml`)
```yaml
defaults:
  code: code-default
  knowledge: research-default
  ops: ops-default
```

### Agent Runtime (Profile → Backend)
```yaml
runtime: advisory | local | cloud   # advisory = text-only (default)
cwd: ${task.repo}  # or ${DELEGATA_ROOT}
model: sonnet | haiku | opus | gemini-3.5-flash | ...
engine: claude | gemini | codex
```

### Policy Files
- `policies/rules.yaml` — type inference, approval, status_after_success, auto_done, critic, optional `max_daily_cost_usd` (daemon UTC-day spend cap)
- `policies/sandbox.yaml` — allowed runners, denied patterns, max runtime, and optional `mode: os` OS-level confinement for local execution (see below)

### Local runner sandbox (`policies/sandbox.yaml`)

Always enforced (both modes): `allowed_runners` allowlist, regex `denied_patterns`, and `max_runtime_seconds`.

Optional OS confinement via `mode`:

| `mode` | Behaviour |
|---|---|
| `none` (default) | Allowlist/denylist only. Backwards compatible. |
| `os` | Wrap the local runner in `sandbox-exec` (macOS) or `bwrap` (Linux). Writes only to the resolved task repo and a dedicated temp directory; network denied unless `allow_network: true`; environment scrubbed (no inherited API keys/tokens). |

Fail-closed guarantees:

- Unknown `mode`, explicit `mode: null`, empty/comment-only/`null` `sandbox.yaml` (when the file exists), or broken/unreadable YAML → block the run (never fall back to unconfined). A **missing** file still defaults to `mode: none`; omitting the `mode` key in an otherwise valid mapping also defaults to `none`.
- `mode: os` when the platform wrapper is missing or the OS is unsupported → block the run (never fall back to unconfined).
- `delegata doctor` reports `sandbox.mode` and wrapper availability; `delegata policy validate` checks the file.

**Read-isolation boundary:** `sandbox.mode: os` confines **writes** (repo + temp only) and **network** (off by default). It does **not** confine **reads**. The runner can still read `$HOME`, `~/.ssh`, `.env`, and other host files via the read-only root. That matters especially if you set `allow_network: true`, because a compromised or overly broad runner could exfiltrate those files. Prefer keeping secrets out of paths the runner can read, and leave network off unless you need it.

Other limitations: Seatbelt/`bwrap` confine the runner process tree, not cloud APIs the runner may call with its own credentials file on disk inside the allowed write roots.

Also under policy / project config:

- `policies/integrations.yaml` — adapter enablement (all disabled by default)
- `projects/registry.yaml` — project name/alias → repo + default agent

## Dependency Resolution (`delegata/deps.py`)

Tasks with `depends_on: [id1, id2]`:
1. Blocked until all deps have status=done
2. If dep fails (blocked), this task also blocked
3. Priority queue respects deps: high-priority waits if deps incomplete

## Approval System

**Auto-approval** (default for code/knowledge):
- Local code edits
- Research/documentation
- Read-only operations

**Required approval** (default for ops):
- External messaging (slack, email)
- Production deploys
- Destructive operations
- Tasks matching external-action keywords or sandbox denied patterns

Override: `uv run delegata approve <task-id>` changes approval → auto and sets sticky `gated: true` when the task was required. Rejecting restores `approval: required` when the task is already required, marked `gated`, or still policy-gated (`infer_approval`), so Approve then Reject then Retry cannot skip an explicit or inferred gate. Each decision is appended to `$DELEGATA_HOME/approvals.jsonl` (`delegata audit`).

## Extension Points

### Add New Engine
1. Create `delegata/engines/your_engine.py`
2. Extend BaseRetryEngine, implement `_execute()` and `_get_api_key()`
3. Register in `engines/index.py` (`ENGINE_CLASSES`) and `engines/constants.py`
4. Set in agent profile: `engine: your_engine`

### Add New Agent
1. Create `agents/your-agent.md` in the repo (a generic default) or under `$DELEGATA_HOME/agents/` (personal)
2. Set runtime (advisory/local/cloud), cwd, model, engine
3. Use in tasks: `agent: your-agent`

### Add Project
1. Register repo + aliases in `$DELEGATA_HOME/projects/registry.yaml` (it overrides the example in the repo)
2. Optional context file `projects/{name}.md`, loaded automatically in prompt

### Add Integration Adapter
1. Subclass `IntegrationAdapter` in `delegata/integrations.py`, register in `ADAPTERS`
2. Enable in `policies/integrations.yaml`
3. Declare on tasks: `integrations: [your-adapter]`

## Token Efficiency

**Prompt structure** (order matters):
1. Agent preamble (concise system prompt)
2. Output contract (expected format)
3. Project context (if set, from projects/)
4. Task body (user request)

**Cost tracking** (per run):
- Input tokens = prompt length
- Output tokens = response length
- Cost = (input × input_price + output × output_price) / 1M

**Optimization tips**:
- Keep agent preambles <500 chars
- Let the selector route simple tasks to fast/ultra-fast models
- Trim project context to essentials
- Break large tasks into smaller ones
