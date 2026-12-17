#!/usr/bin/env bash
# Build the wheel, install it into a clean venv outside the checkout, and
# exercise core CLI commands with a fresh DELEGATA_HOME. Fails if anything
# still needs the git tree.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
WORK="$(mktemp -d "${TMPDIR:-/tmp}/delegata-wheel-smoke.XXXXXX")"
cleanup() { rm -rf "$WORK"; }
trap cleanup EXIT

echo "wheel-smoke workdir: $WORK"
cd "$WORK"

uv build --out-dir "$WORK/dist" "$ROOT"
WHL="$(echo "$WORK"/dist/delegata-*.whl)"
test -f "$WHL"

uv venv "$WORK/venv"
# Install only the wheel — no editable path, no checkout on PYTHONPATH.
uv pip install --python "$WORK/venv/bin/python" "$WHL"

export PATH="$WORK/venv/bin:$PATH"
export DELEGATA_HOME="$WORK/home"
unset XDG_CONFIG_HOME

# Prove the process cannot see the checkout via cwd.
cd "$WORK"
test "$(pwd)" != "$ROOT"
case "$(pwd)" in
  "$ROOT"/*) echo "error: smoke cwd is under the checkout" >&2; exit 1 ;;
esac

delegata --version
delegata --help >/dev/null
delegata init
test -f "$DELEGATA_HOME/.initialized"
test -f "$DELEGATA_HOME/memory/identity.md"
test -f "$DELEGATA_HOME/.env"

delegata status
delegata agents | grep -q code-default
delegata policy validate

# doctor exits non-zero on a fresh wheel install: missing engine keys and the
# example registry placeholder. Assert those diagnostics, not a bare exit code.
set +e
doctor_out="$(delegata doctor 2>&1)"
doctor_ec=$?
set -e
echo "$doctor_out"
echo "$doctor_out" | grep -q "$DELEGATA_HOME"
echo "$doctor_out" | grep -q "policies/rules.yaml loads and is valid"
echo "$doctor_out" | grep -q "At least one engine configured"
echo "$doctor_out" | grep -q "/path/to/delegata"
echo "$doctor_out" | grep -qE '[0-9]+ problem\(s\) found'
test "$doctor_ec" -ne 0

echo "wheel-smoke ok"
