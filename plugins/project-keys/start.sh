#!/bin/sh
# Codex resolves the MCP working directory relative to the installed plugin.
set -eu
cd "$(dirname "$0")"
exec /bin/sh ./python.sh ./server.py "$@"
