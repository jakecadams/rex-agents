#!/usr/bin/env bash
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
XDG_CONFIG_HOME="${XDG_CONFIG_HOME:-$HOME/.config}"
REX_CONFIG_DIR="$XDG_CONFIG_HOME/rex"
BIN_DIR="$HOME/.local/bin"

mkdir -p "$BIN_DIR" "$REX_CONFIG_DIR"

chmod +x "$REPO_DIR/bin/rex-agents"
ln -sfn "$REPO_DIR/bin/rex-agents" "$BIN_DIR/rex-agents"
ln -sfn "$REPO_DIR/lua/rex_agents.lua" "$REX_CONFIG_DIR/rex_agents.lua"

echo "Linked $BIN_DIR/rex-agents -> $REPO_DIR/bin/rex-agents"
echo "Linked $REX_CONFIG_DIR/rex_agents.lua -> $REPO_DIR/lua/rex_agents.lua"

case ":$PATH:" in
  *":$BIN_DIR:"*) ;;
  *) echo "Note: add $BIN_DIR to your PATH to invoke \`rex-agents\` directly from your shell." ;;
esac

exec "$BIN_DIR/rex-agents" setup "$@"
