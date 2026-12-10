#!/bin/bash
# register-appex.sh: make Launch Services and pluginkit know only THIS app's File
# Provider extension. Older registered copies of the same extension ID would
# otherwise sometimes launch instead (an old appex beside a new browser).
#
#   scripts/register-appex.sh path/to/Caracol.app      (DRY_RUN=1: print, change nothing)
#
# Run after signing. Never uses `pluginkit -r` (it drops the whole identifier);
# old copies are removed with `lsregister -u` on their containing .app.
set -uo pipefail
APP="$(cd "${1:?usage: register-appex.sh <Product>.app}" && pwd)"
LSREG=/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister
run() { if [[ -n "${DRY_RUN:-}" ]]; then echo "[dry-run] $*"; else "$@" || echo "WARNING: $* failed."; fi; }
# registered_paths <id>: appex paths pluginkit knows for the ID (last tab field).
registered_paths() { pluginkit -m -A -D -v -i "$1" 2>/dev/null | awk -F'\t' '$NF ~ /\.appex$/ {print $NF}'; }

shopt -s nullglob
for x in "$APP"/Contents/PlugIns/*.appex; do
  id="$(/usr/libexec/PlistBuddy -c 'Print :CFBundleIdentifier' "$x/Contents/Info.plist")" || continue
  while IFS= read -r p; do
    [[ "$p" == "$APP"/* ]] && continue
    old="${p%%/Contents/PlugIns/*}"
    echo "Unregistering older copy of $id: $old"
    run pkill -f "$old/Contents/PlugIns/"   # exit 1 = no such process: fine
    run "$LSREG" -u "$old"
  done < <(registered_paths "$id")
  run pkill -f "$APP/Contents/PlugIns/"     # a still-running extension of a previous build at this path
  run "$LSREG" -f "$APP"
  run pluginkit -a "$x"
  [[ -n "${DRY_RUN:-}" ]] && continue
  others="$(registered_paths "$id" | grep -vxF "$x")"
  if [[ -n "$others" ]]; then
    echo "WARNING: $id is still registered at other paths:"; echo "$others"
  elif registered_paths "$id" | grep -qxF "$x"; then
    echo "Registered only: $x"
  else
    echo "WARNING: $id is not registered at $x."
  fi
done
exit 0
