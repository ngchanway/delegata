# Copilot instructions

This repository's instructions for AI assistants live in `AGENTS.md` at the repo root. Read it first; it is the single source of truth.

Copilot surfaces that do not load AGENTS.md (for example Copilot Chat on github.com) should still follow these essentials:

- Before finishing, run every command in the AGENTS.md "Commands" block (ruff format check, ruff lint, pytest with coverage, coverage gates, smoke test, policy validate, AGENTS.md check, gitleaks).
- Integration adapters only write drafts; never add code that sends anything externally.
- Never weaken approval gates or loosen `policies/rules.yaml` / `policies/sandbox.yaml` without an explicit human request.
- Tests must use the isolated `tmp_paths` fixture and mocked engines.
- Never commit secrets, runtime or personal state, absolute machine paths, or employer/client material.
