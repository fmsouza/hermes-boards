#!/usr/bin/env bash
# Install the Boards desktop half as a STANDALONE desktop plugin for a Hermes home
# (default ~/.hermes; pass another home or HERMES_HOME to target a profile/VM home).
#
# Why: when the plugin is installed as a unified agent package (plugins/boards with
# desktop/plugin.js), Hermes' reconcile copies that half into desktop-plugins/boards/
# and writes a .hermes-package.json marker beside it. The desktop app and the Webapp
# read that marker as "opt-in" (defaultEnabled: false), so Boards is listed in
# Settings -> Plugins but stays OFF until every browser flips it on — boards are not
# visible in the Webapp at first. A standalone copy (no marker, and byte-different
# from the package half so reconcile leaves it alone) loads by default everywhere.
#
# Re-run this after every `hermes plugins update boards` (the package half changes;
# this copies the new file with the distinguishing header and drops any marker).
set -euo pipefail

HERE="$(cd "$(dirname "$0")/.." && pwd)"
HERMES_DIR="${1:-${HERMES_HOME:-$HOME/.hermes}}"
SRC="$HERMES_DIR/plugins/boards/desktop/plugin.js"
[ -f "$SRC" ] || SRC="$HERE/desktop/plugin.js"
if [ ! -f "$SRC" ]; then
  echo "error: desktop/plugin.js not found (looked in $HERMES_DIR/plugins/boards/desktop and $HERE/desktop)" >&2
  exit 1
fi

DEST_DIR="$HERMES_DIR/desktop-plugins/boards"
mkdir -p "$DEST_DIR"
{
  echo "// standalone copy: kept distinct from the agent package's desktop half so Hermes Desktop and the Webapp load Boards by default"
  cat "$SRC"
} > "$DEST_DIR/plugin.js"
rm -f "$DEST_DIR/.hermes-package.json"
echo "Boards desktop half installed standalone at $DEST_DIR/plugin.js"
echo "Reload: ⌘K -> Reload desktop plugins (Desktop) or refresh the Webapp page."
