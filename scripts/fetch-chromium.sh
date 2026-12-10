#!/bin/bash
# fetch-chromium.sh: get depot_tools and a Chromium checkout at the tag in
# chromium.version, at CHROMIUM_SRC (caracol.conf). An existing checkout is
# reused. A first fetch downloads about 30 GB and takes hours.
#
#   scripts/fetch-chromium.sh [--src DIR]
source "$(dirname "$0")/common.sh"
while [[ $# -gt 0 ]]; do
  case "$1" in
    --src) CHROMIUM_SRC="$2"; shift 2 ;;
    -h|--help) sed -n '2,6p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) die "Unknown option: $1" ;;
  esac
done
use_src
CHECKOUT="$(dirname "$SRC")"

[[ "$(uname -s)" == Darwin ]] || die "Caracol builds on macOS only."
xcodebuild -version >/dev/null 2>&1 || die "Full Xcode is required: sudo xcode-select -s /Applications/Xcode.app"
[[ "$(basename "$SRC")" == src ]] || die "CHROMIUM_SRC must end in /src (gclient's layout): $SRC"

if ! command -v gclient >/dev/null; then
  log "Installing depot_tools into $DEPOT_TOOLS"
  git clone --depth 1 https://chromium.googlesource.com/chromium/tools/depot_tools.git "$DEPOT_TOOLS"
fi

if [[ -d "$SRC/.git" ]]; then
  log "Reusing the checkout at $SRC"
else
  log "Fetching Chromium into $CHECKOUT (hours)"
  mkdir -p "$CHECKOUT"
  ( cd "$CHECKOUT" && fetch --nohooks chromium )
fi

# Never throw away work: a checkout with changes to tracked files stops here.
git -C "$SRC" diff --quiet --ignore-submodules=all HEAD -- ||
  die "$SRC has uncommitted changes. Commit or stash them first."
log "Checking out $TAG"
git -C "$SRC" fetch origin "+refs/tags/$TAG:refs/tags/$TAG"
git -C "$SRC" checkout -q "refs/tags/$TAG"

log "gclient sync (the dependencies of $TAG)"
( cd "$CHECKOUT" && gclient sync -D --with_branch_heads --with_tags --nohooks )
( cd "$CHECKOUT" && gclient runhooks )
log "Chromium $TAG is at $SRC"
