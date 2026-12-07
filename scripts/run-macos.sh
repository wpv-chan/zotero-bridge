#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
export ZOTERO_LIBRARY_TYPE=users
export ZOTERO_LIBRARY_ID="$1"
ZOTERO_API_KEY=$(/usr/bin/security find-generic-password -a "$1" -s zotero-bridge -w)
export ZOTERO_API_KEY
exec .venv/bin/python desktop.py
