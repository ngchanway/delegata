# delegata

## Goals

Personal task system for capturing work and delegating to typed Cursor agents.

## Conventions

- Tasks live in `$DELEGATA_HOME/work/` with YAML frontmatter.
- Generic agent profiles live in `agents/`. Personal profiles override them from `$DELEGATA_HOME/agents/`.
- Run logs live in `$DELEGATA_HOME/runs/`.
- Orchestrator CLI: `uv run delegata` from the repo root.

## Links

- [Cursor SDK](https://cursor.com/docs/api/sdk/typescript)
- Delegation policy: `policies/delegation.md`
