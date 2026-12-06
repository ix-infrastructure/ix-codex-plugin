#!/usr/bin/env bash
# Copyright 2026 Ix Infrastructure Inc.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
INSTALLER="$SCRIPT_DIR/scripts/install_codex_integration.py"

print_help() {
  cat <<'EOF'
ix-codex-plugin installer wrapper

Usage:
  ./install.sh --repo /path/to/project [--plugin] [--hooks] [--mcp] [--mode copy|symlink] [--force]
  ./install.sh --home [--plugin] [--hooks] [--mcp] [--mode copy|symlink] [--force]

Examples:
  ./install.sh --repo /path/to/project --plugin
  ./install.sh --repo /path/to/project --plugin --hooks
  ./install.sh --repo /path/to/project --plugin --hooks --mode symlink
  ./install.sh --home --plugin --hooks
  ./install.sh --home --hooks --mcp

Flags:
  --plugin   Copy/register the ix-memory Codex plugin in a local marketplace
  --hooks    Install the .codex hook bundle (session, prompt, pre/post tool, stop)
  --mcp      Register the Ix CLI's MCP server (`ix mcp`) with Codex

Notes:
  - If none of --plugin, --hooks, or --mcp is passed, the installer defaults to
    --plugin --hooks. --mcp is opt-in: the MCP server's tools are listed in every
    Codex request, used or not.
  - Re-running upgrades in place; --force is not needed for that.
  - --plugin does not activate the plugin in Codex. Restart Codex, then install or enable
    'ix-memory' from the marketplace before its skills appear.
  - Local Codex plugins do not reliably expose skill autocomplete, so type `$ix-tutorial`
    manually after enabling the plugin instead of waiting for it to appear in a picker.
  - This wrapper forwards all arguments to scripts/install_codex_integration.py.
EOF
}

if command -v python3 >/dev/null 2>&1; then
  PYTHON_BIN="python3"
elif command -v python >/dev/null 2>&1; then
  PYTHON_BIN="python"
else
  echo "python3 or python is required to run the installer." >&2
  exit 1
fi

if [[ "${1:-}" == "--help" || "${1:-}" == "-h" ]]; then
  print_help
  echo
  exec "$PYTHON_BIN" "$INSTALLER" --help
fi

exec "$PYTHON_BIN" "$INSTALLER" "$@"
