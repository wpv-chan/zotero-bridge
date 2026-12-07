#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
root=$(pwd -P)
library_id=${1:-}
if ! [[ "$library_id" =~ ^[0-9]+$ ]]; then
    echo 'Usage: bash scripts/setup-macos.sh NUMERIC_USER_ID' >&2
    exit 2
fi
codex_bin=$(command -v codex || true)
if [[ -z "$codex_bin" ]]; then
    codex_bin=/Applications/Codex.app/Contents/Resources/codex
fi
if [[ ! -x "$codex_bin" ]]; then
    echo 'Install the Codex app in Applications or install the Codex CLI, then retry.' >&2
    exit 1
fi
python_bin=${PYTHON_BIN:-python3}
"$python_bin" -c 'import sys; sys.exit(0 if sys.version_info >= (3,11) else "Install Python 3.11 or newer and retry.")'
"$python_bin" -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
echo 'Enter your Zotero API key at the macOS Keychain password prompt.'
/usr/bin/security add-generic-password -U -a "$library_id" -s zotero-bridge -w
"$codex_bin" mcp add zotero -- /bin/bash "$root/scripts/run-macos.sh" "$library_id"
echo 'Restart Codex and open a new local chat to use Zotero.'
