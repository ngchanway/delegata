## What changed

<!-- One short paragraph. Do not paste personal, employer, or client material. -->

## Checks

- [ ] `uv run ruff format --check .`
- [ ] `uv run ruff check .`
- [ ] `uv run python -m pytest --cov=delegata --cov-report=term --cov-report=json`
- [ ] `uv run python scripts/check_coverage.py`
- [ ] `bash scripts/smoke.sh`
- [ ] `uv run delegata policy validate`
- [ ] `uv run python scripts/check_agents_md.py`
- [ ] `bash scripts/gitleaks.sh`

## Definition of done

- [ ] New or changed behaviour has tests. Safety-gate changes have a test that the gate still holds.
- [ ] `CHANGELOG.md` has an Unreleased entry for user-visible changes.
- [ ] README, docs, and `AGENTS.md` match the commands and layout.
- [ ] No secrets, runtime state, machine paths, or employer/client material.
- [ ] Approval gates, draft-only adapters, and `policies/rules.yaml` / `policies/sandbox.yaml` are unchanged, or the change is explicitly requested and tested.
