# Daily workflow

Delegata keeps tasks as markdown under `$DELEGATA_HOME` (default `~/.delegata`). Run `delegata init` once before the first capture.

## Capture and triage

```bash
uv run delegata capture "Summarise the README in three bullets"
uv run delegata capture "[delegata] Fix the typo in docs/architecture.md"
uv run delegata triage
uv run delegata status
```

A `[tag]` is a project name or alias from `$DELEGATA_HOME/projects/registry.yaml`. The example registry maps `delegata` and `task-system` to this checkout after `delegata init` rewrites the placeholder path.

## Run

```bash
uv run delegata run --dry-run
uv run delegata approve <task-id>    # only when approval is required
uv run delegata run
uv run delegata task done <task-id> --note "Looks good"
```

Ops tasks and anything that matches an external-action keyword or a sandbox denied pattern stay `approval: required` until you approve them. Adapters only write drafts under `$DELEGATA_HOME/drafts/`.

For `runtime: local` agents, `policies/sandbox.yaml` always applies an allowlist/denylist. Optional `mode: os` adds OS-level write/network confinement (`sandbox-exec` / `bwrap`); it does not block reads of `$HOME` / secrets on disk. See [architecture.md](architecture.md#local-runner-sandbox-policiessandboxyaml).

## Routing

`policies/routing.yaml` in the repo is the generic default. A file with the same name in `$DELEGATA_HOME/policies/` replaces it. Rules are first-match: project (if set) plus keywords, then the type defaults (`code` → `code-default`, `knowledge` → `research-default`, `ops` → `ops-default`).

Personal agent profiles go in `$DELEGATA_HOME/agents/`. A same-named file overrides the repo profile.

## Unattended

See [daemon.md](daemon.md) for running `delegata daemon start --cycles 1` on a schedule. Tasks that need approval are skipped until you approve them.
