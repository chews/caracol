# common.sh: sourced by the other scripts. Reads chromium.version, deps.conf and
# caracol.conf (or $CARACOL_CONF), and puts depot_tools on PATH.
# shellcheck shell=bash
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
log() { printf '\n\033[1;34m==> %s\033[0m\n' "$*"; }
die() { printf '\033[1;31mERROR: %s\033[0m\n' "$*" >&2; exit 1; }

TAG="$(tr -d '[:space:]' < "$REPO/chromium.version")"
# shellcheck source=../deps.conf
source "$REPO/deps.conf"
CONF="${CARACOL_CONF:-$REPO/caracol.conf}"
# shellcheck disable=SC1090
[[ -f "$CONF" ]] && source "$CONF"

CHROMIUM_SRC="${CHROMIUM_SRC:-$HOME/chromium/src}"
BUNDLE_ID="${BUNDLE_ID:-com.example.Caracol}"
TEAM_ID="${TEAM_ID:-}"
SIGN_PROFILE="${SIGN_PROFILE:-}"
JOBS="${JOBS:-6}"
BUILD_FUSE="${BUILD_FUSE:-0}"
OUT="out/Release"
PREBUILT_DIR="third_party/caracol_prebuilt"   # GN copies the FFI dylibs from here

# use_src: call after option parsing (--src). Sets SRC and finds depot_tools
# (on PATH, or DEPOT_TOOLS, default next to the gclient checkout).
use_src() {
  SRC="$CHROMIUM_SRC"
  DEPOT_TOOLS="${DEPOT_TOOLS:-$(dirname "$(dirname "$SRC")")/depot_tools}"
  command -v gclient >/dev/null || export PATH="$DEPOT_TOOLS:$PATH"
  export DEPOT_TOOLS_METRICS=0
}
