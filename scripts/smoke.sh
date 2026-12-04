#!/usr/bin/env bash
# Smoke test: capture → triage → run --dry-run → run with a mocked engine.
# Runs the CLI end-to-end lifecycle tests in an isolated temp workspace.
set -euo pipefail
cd "$(dirname "$0")/.."

uv run python -m pytest \
  tests/test_readiness_l1.py::test_cli_lifecycle_capture_to_done \
  tests/test_run.py::test_dry_run_does_not_invoke_engine \
  tests/test_run.py::test_run_success_transitions_to_done_for_auto_knowledge \
  -q "$@"

echo "Smoke test passed."
