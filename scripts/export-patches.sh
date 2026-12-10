#!/bin/bash
# export-patches.sh: write branch caracol (the commits since the tag in
# chromium.version) to patches/, one git format-patch file per commit. Old
# patches/*.patch files are replaced.
#
#   scripts/export-patches.sh [--src DIR]
source "$(dirname "$0")/common.sh"
while [[ $# -gt 0 ]]; do
  case "$1" in
    --src) CHROMIUM_SRC="$2"; shift 2 ;;
    -h|--help) sed -n '2,6p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) die "Unknown option: $1" ;;
  esac
done
use_src
g() { git -C "$SRC" "$@"; }
g rev-parse -q --verify refs/heads/caracol >/dev/null || die "No branch caracol in $SRC."
g merge-base --is-ancestor "refs/tags/$TAG" caracol ||
  die "Branch caracol is not based on $TAG (chromium.version)."
n="$(g rev-list --count "refs/tags/$TAG..caracol")"
(( n > 0 )) || die "Branch caracol has no commits since $TAG."

rm -f "$REPO"/patches/*.patch
mkdir -p "$REPO/patches"
g format-patch --binary --no-signature --zero-commit --no-stat -o "$REPO/patches" "refs/tags/$TAG..caracol" >/dev/null
log "$n patches in $REPO/patches"
ls "$REPO/patches"
