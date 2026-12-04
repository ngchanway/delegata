# Coding-assistant context

Instructions for Cursor, GitHub Copilot, Google Antigravity, and Claude Code live in `AGENTS.md` at the repository root. That file is the only copy those tools should load.

| File | Who reads it |
|---|---|
| `AGENTS.md` | Cursor, Antigravity, Copilot cloud agent and code review, Claude Code (via the import below) |
| `CLAUDE.md` | Claude Code. One line: `@AGENTS.md` |
| `.github/copilot-instructions.md` | Copilot Chat on github.com, which does not load `AGENTS.md` |

There is no `GEMINI.md`, `.agents/`, `.cursorrules`, or `.ai-instructions`. Those would either duplicate `AGENTS.md` or point at a format the tools are leaving behind.

Design notes are in [../architecture.md](../architecture.md). Code style is in [../conventions.md](../conventions.md). `scripts/check_agents_md.py` fails CI if the commands in `AGENTS.md` drift from `.github/workflows/ci.yml`, if a pointer file is missing, or if a tracked text file contains a personal home-directory path. An optional denylist of extra terms is the `DELEGATA_DENYLIST` environment variable or CI secret. The terms are not stored in the repository.
