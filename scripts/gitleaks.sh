#!/usr/bin/env bash
# Install the pinned gitleaks binary (if needed) and scan this repo.
# `bash scripts/gitleaks.sh --install-only` only fetches the binary.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

VERSION="8.30.1"
PREFIX="gitleaks_${VERSION}"
DEST_DIR="$ROOT/.tools"
BIN="$DEST_DIR/gitleaks"
INSTALL_ONLY=0
if [[ "${1:-}" == "--install-only" ]]; then
  INSTALL_ONLY=1
fi

os="$(uname -s)"
arch="$(uname -m)"
case "${os}-${arch}" in
  Linux-x86_64) asset="${PREFIX}_linux_x64.tar.gz"; sum="551f6fc83ea457d62a0d98237cbad105af8d557003051f41f3e7ca7b3f2470eb" ;;
  Linux-aarch64) asset="${PREFIX}_linux_arm64.tar.gz"; sum="e4a487ee7ccd7d3a7f7ec08657610aa3606637dab924210b3aee62570fb4b080" ;;
  Darwin-arm64) asset="${PREFIX}_darwin_arm64.tar.gz"; sum="b40ab0ae55c505963e365f271a8d3846efbc170aa17f2607f13df610a9aeb6a5" ;;
  Darwin-x86_64) asset="${PREFIX}_darwin_x64.tar.gz"; sum="dfe101a4db2255fc85120ac7f3d25e4342c3c20cf749f2c20a18081af1952709" ;;
  *)
    echo "gitleaks: unsupported platform ${os}-${arch}." >&2
    echo "Install gitleaks ${VERSION} yourself and re-run." >&2
    exit 1
    ;;
esac

if [[ ! -x "$BIN" ]]; then
  mkdir -p "$DEST_DIR"
  url="https://github.com/gitleaks/gitleaks/releases/download/v${VERSION}/${asset}"
  archive="$DEST_DIR/${asset}"
  echo "Downloading gitleaks ${VERSION} (${asset})"
  curl -fsSL "$url" -o "$archive"
  if command -v sha256sum >/dev/null 2>&1; then
    echo "${sum}  ${archive}" | sha256sum -c -
  else
    echo "${sum}  ${archive}" | shasum -a 256 -c -
  fi
  tar -xzf "$archive" -C "$DEST_DIR" gitleaks
  chmod +x "$BIN"
  rm -f "$archive"
fi

if [[ "$INSTALL_ONLY" -eq 1 ]]; then
  echo "gitleaks ${VERSION} installed at ${BIN}"
  exit 0
fi

# Scans git history when a checkout is present (CI uses fetch-depth: 0).
"$BIN" detect --source "$ROOT" --redact --no-banner --exit-code 1
echo "gitleaks: no leaks found."
