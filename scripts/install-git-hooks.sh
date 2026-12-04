#!/usr/bin/env bash
# Point this clone at scripts/hooks (pre-commit gitleaks, pre-push gates).
set -euo pipefail
root="$(git rev-parse --show-toplevel)"
cd "$root"
git config core.hooksPath scripts/hooks
chmod +x scripts/hooks/pre-commit scripts/hooks/pre-push scripts/gitleaks.sh
echo "Git hooks installed (core.hooksPath=scripts/hooks)."
echo "The pre-commit hook downloads the pinned gitleaks binary on first use if it is missing."
