# Evals

Delegata keeps two golden-case suites under `evals/golden/`, following
[Anthropic's agent-eval guidance](https://www.anthropic.com/research/demystifying-evals-for-ai-agents):
a near-100% offline **regression** gate, and a live **capability** suite that
tracks improvement without blocking merges.

## Regression (offline, CI gate)

- Cases use `suite: regression` (the default).
- Layer A (`layer: deterministic`) replays a recorded worker `result` through
  `evaluate_deterministic`.
- Layer B (`layer: critic`) replays a recorded `critic_reply` through the real
  `evaluate_with_critic` path with **no model call**.
- Layer outcome (`layer: outcome`) runs a declared check command against
  fixtures materialised in a throwaway temp directory (optionally a git repo /
  worktree). Invalid specs, non-zero exits, and timeouts fail closed; temp
  dirs are always cleaned up; the real working tree is never modified.
- Cost is always **$0**. No API keys. No network.
- CI runs this in `.github/workflows/ci.yml` on every PR and push to `main`:

```bash
uv run delegata eval run --suite regression --json eval-results.json
```

A failing regression case fails the required `test` check. Case ids must be
unique across **all** suites so a capability case can graduate by changing only
`suite`.

## Capability (tracked only)

- Cases use `suite: capability` with either:
  - `layer: critic` — hand-labelled `reference` string; live LLM critic grades
    the recorded worker `result` against that reference and the task acceptance
    criteria; or
  - `layer: outcome` — same offline outcome grader as regression ($0, no API).
- Default critic: **Gemini** engine, model **`gemini-3.1-flash-lite`** (pinned;
  same model id as the production critic in `agents/critic.md`, but the
  capability harness remains a separate live suite with its own cost cap).
- Default trials: **`k=3`**. Per case the harness reports trial outcomes plus
  `pass_rate` (fraction of that case's trials that passed), `pass_at_k` (at least
  one trial ok), and `pass_all_k` / `pass^k` (every trial of k ok). Suite-level
  **`pass^1`** is the mean per-case `pass_rate` (not `pass@k`). Example: trials
  `[True, False, False]` → `pass_rate` / contribution to `pass^1` = `1/3`,
  `pass@k` = true, `pass^k` = false. Deterministic outcome cases run one real
  check and replicate the result across the k trial slots so suite-level
  `pass^k` stays comparable.
- Hard spend cap: **`--max-cost-usd`**, default **`0.50`**. Spend comes from
  actual token usage × registry prices in `delegata/engines/models.py`. Once
  cumulative spend reaches the cap, no further critic calls start; JSON records
  exact spend, token counts, and `budget_hit`. Outcome cases never consume budget.
- When critic credentials are missing, critic cases are skipped
  (`skip_reason: no_credentials`) and outcome cases still run offline.

### Run locally

```bash
# Outcome cases are always offline. Critic cases need GEMINI_API_KEY
# (environment, keyring, or $DELEGATA_HOME/.env).
uv run delegata eval run --suite capability \
  --trials 3 \
  --max-cost-usd 0.50 \
  --json capability-results.json
```

Overrides (CLI wins over env):

| Flag / env | Default |
|---|---|
| `--engine` / `DELEGATA_EVAL_ENGINE` | `gemini` |
| `--model` / `DELEGATA_EVAL_MODEL` | `gemini-3.1-flash-lite` |
| `--trials` | `3` |
| `--max-cost-usd` | `0.50` |

Capability results never change the exit code except for malformed golden
files or invalid flags. `--suite regression` and `--suite golden` stay fully
offline and never call a model; capability critic cases are excluded from the
offline golden path (outcome capability cases are graded only via
`--suite capability`).

### Weekly GitHub Actions workflow

`.github/workflows/eval-capability.yml` runs on a weekly schedule (Monday
06:00 UTC) and on `workflow_dispatch`. It is **not** a required check and is
not part of `ci.yml`, so it cannot block PR merges.

- Uses the `GEMINI_API_KEY` repository secret.
- Runs `delegata eval run --suite capability --trials 3 --max-cost-usd 0.50`
  with the pinned Gemini model.
- Best-effort downloads the prior week's `capability-results` artefact
  (iterating recent successful runs until one actually has the artefact) and
  reports week-over-week **`pass^1`** (mean `pass_rate`) / **`pass^k`** deltas
  in `$GITHUB_STEP_SUMMARY` (via `scripts/format_capability_summary.py`, with a
  bare-`python3` fallback if the venv is unavailable). Missing baselines, empty
  suites, and single-trial runs are handled without crashing. Skipped critic
  cases (e.g. `no_credentials`) are counted separately from failures.
- Uploads `capability-results.json` as an artefact (`if: always()`).
- On **scheduled** runs, if `GEMINI_API_KEY` is not configured, the job skips
  cleanly instead of failing. `workflow_dispatch` still requires the secret.

To enable the weekly job: repository **Settings → Secrets and variables →
Actions → New repository secret** named `GEMINI_API_KEY`.

## Authoring golden cases

Regression critic case (offline replay):

```yaml
id: example-regression-critic
suite: regression
layer: critic
# ... task fields, result ...
critic_reply: '{"pass": true, "scores": {}, "failures": [], "feedback": ""}'
expect_pass: true
```

Capability critic case (live grading):

```yaml
id: example-capability
suite: capability
layer: critic
# ... task fields, result ...
reference: |
  Hand-labelled reference answer the critic should expect.
expect_pass: true
```

Outcome case (offline code check; regression or capability):

```yaml
id: example-outcome
suite: capability
layer: outcome
outcome:
  files:
    hello.txt: "hello\n"
  git:
    init: true
    commit: true
    worktree: false
  check:
    command: ["python", "-c", "print('OK')"]
    timeout_seconds: 15
    expect_exit_code: 0
    expect_stdout_contains: OK
    expect_files:
      - path: hello.txt
        contains: "hello"
expect_pass: true
```
