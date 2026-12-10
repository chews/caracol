#!/bin/bash
# build.sh: build Caracol.app from Chromium (chromium.version) and patches/.
#
#   scripts/build.sh [--src DIR] [--skip-deps] [--no-sign] [--jobs N]
#
#   --src DIR    Chromium's src folder (default CHROMIUM_SRC in caracol.conf)
#   --skip-deps  do not build the Rust libraries again (they must be there already)
#   --no-sign    leave the app as the linker signed it (ad-hoc)
#   --jobs N     compile jobs (default JOBS in caracol.conf, else 6)
#
# siso runs -offline (local only). Steps: fetch Chromium if the src folder is missing (scripts/fetch-chromium.sh);
# branch caracol = tag + patches (scripts/apply-patches.sh); BUNDLE_ID and TEAM_ID
# into chrome/app/theme/chromium/BRANDING; out/Release/args.gn if missing; gn gen;
# the Rust libraries (scripts/build-deps.sh); autoninja chrome and
# caracol_unittests; the app into dist/Caracol.app; sign (scripts/sign.sh);
# caracol_unittests.
source "$(dirname "$0")/common.sh"
SKIP_DEPS=0; NO_SIGN=0
while [[ $# -gt 0 ]]; do
  case "$1" in
    --src)       CHROMIUM_SRC="$2"; shift 2 ;;
    --skip-deps) SKIP_DEPS=1; shift ;;
    --no-sign)   NO_SIGN=1; shift ;;
    --jobs)      JOBS="$2"; shift 2 ;;
    -h|--help)   sed -n '2,17p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) die "Unknown option: $1" ;;
  esac
done
use_src
[[ "$JOBS" =~ ^[1-9][0-9]*$ ]] || die "--jobs needs a number, not '$JOBS'."
[[ "$(uname -s)" == Darwin ]] || die "Caracol builds on macOS only."
if pgrep -x siso >/dev/null || pgrep -x ninja >/dev/null || pgrep -f autoninja >/dev/null; then
  die "Another ninja/siso is running. Run one build at a time."
fi
caffeinate -dims -w $$ &

# ------------------------------------------------------------ source tree ---
[[ -d "$SRC/.git" ]] || "$REPO/scripts/fetch-chromium.sh" --src "$SRC"
"$REPO/scripts/apply-patches.sh" --src "$SRC"

# Touch ID passkeys and the File Provider use "<MAC_TEAM_ID>.<MAC_BUNDLE_ID>" (keychain
# group, app group). Only write the file when it differs: a new time costs a rebuild.
BRANDING="$SRC/chrome/app/theme/chromium/BRANDING"
grep -qx "MAC_BUNDLE_ID=$BUNDLE_ID" "$BRANDING" ||
  sed -i '' -e "s/^MAC_BUNDLE_ID=.*/MAC_BUNDLE_ID=$BUNDLE_ID/" "$BRANDING"
grep -qx "MAC_TEAM_ID=$TEAM_ID" "$BRANDING" ||
  sed -i '' -e "s/^MAC_TEAM_ID=.*/MAC_TEAM_ID=$TEAM_ID/" "$BRANDING"
PRODUCT="$(sed -n 's/^PRODUCT_FULLNAME=//p' "$BRANDING")"

if [[ ! -f "$SRC/$OUT/args.gn" ]]; then
  log "Writing $OUT/args.gn"
  mkdir -p "$SRC/$OUT"
  cat > "$SRC/$OUT/args.gn" <<'EOF'
target_cpu = "arm64"
is_debug = false
is_component_build = false
dcheck_always_on = false
# Proprietary codecs: H.264/AAC/MP3 in ffmpeg, HEVC via VideoToolbox.
proprietary_codecs = true
ffmpeg_branding = "Chrome"
# Smaller, faster build: no debug symbols.
symbol_level = 0
blink_symbol_level = 0
v8_symbol_level = 0
enable_stripping = true
EOF
fi
log "gn gen $OUT"
( cd "$SRC" && gn gen "$OUT" )

# ------------------------------------------------------------------ build ---
# GN copies the dylibs from third_party/caracol_prebuilt, so they come first.
if (( SKIP_DEPS )); then
  for n in librelate_ffi.dylib libcaracol_llm.dylib; do
    [[ -f "$SRC/$PREBUILT_DIR/$n" ]] || die "--skip-deps, but $SRC/$PREBUILT_DIR/$n is missing."
  done
else
  "$REPO/scripts/build-deps.sh" --src "$SRC"
fi

START=$(date +%s)
log "autoninja chrome ($JOBS jobs)"
( cd "$SRC" && autoninja -j "$JOBS" -offline -C "$OUT" chrome )
# A failed test build must not lose the app, and a stale test binary must never run.
TESTS_BUILT=1
log "autoninja caracol_unittests ($JOBS jobs)"
( cd "$SRC" && autoninja -j "$JOBS" -offline -C "$OUT" caracol_unittests ) ||
  { TESTS_BUILT=0; rm -f "$SRC/$OUT/caracol_unittests"; }
echo "Build took $(( ($(date +%s) - START) / 60 )) minutes."

# ---------------------------------------------------------------- package ---
APP_SRC="$SRC/$OUT/$PRODUCT.app"
[[ -d "$APP_SRC" ]] || die "Build finished but $APP_SRC is missing."
DEST="$REPO/dist/$PRODUCT.app"
log "Packaging $DEST"
mkdir -p "$REPO/dist"
rm -rf "$DEST"
ditto "$APP_SRC" "$DEST"
FW="$DEST/Contents/Frameworks/$PRODUCT Framework.framework/Versions/Current"

# The FFI dylibs belong only in the framework's Libraries/ (the framework binary
# and the utility process load them through @loader_path/Libraries).
find "$DEST" \( -name librelate_ffi.dylib -o -name libcaracol_llm.dylib \) -delete
mkdir -p "$FW/Libraries"
cp "$SRC/$PREBUILT_DIR/librelate_ffi.dylib" "$SRC/$PREBUILT_DIR/libcaracol_llm.dylib" "$FW/Libraries/"

# Optional FUSE helpers (GPL-3.0-or-later), next to Chromium's own helpers, where
# the supervisor looks. FUSE-T or macFUSE must be installed to build them.
if [[ "$BUILD_FUSE" == 1 ]]; then
  log "Building caracol_tabfs (static FUSE-T)"
  make -C "$REPO/helpers/tabfs" clean >/dev/null
  make -C "$REPO/helpers/tabfs" STATIC=1 caracol_tabfs
  cp "$REPO/helpers/tabfs/caracol_tabfs" "$FW/Helpers/"
  if [[ -e /usr/local/lib/libfuse.2.dylib ]]; then
    log "Building caracol_tabfs_macfuse (macFUSE, FSKit)"
    make -C "$REPO/helpers/tabfs" BACKEND=macfuse caracol_tabfs_macfuse
    cp "$REPO/helpers/tabfs/caracol_tabfs_macfuse" "$FW/Helpers/"
  else
    echo "WARNING: macFUSE is not installed; caracol_tabfs_macfuse is not packaged."
  fi
fi

# The File Provider extension, built by GN with chrome.
APPEX_SRC="$SRC/$OUT/CaracolFileProvider.appex"
if [[ -d "$APPEX_SRC" ]]; then
  mkdir -p "$DEST/Contents/PlugIns"
  ditto "$APPEX_SRC" "$DEST/Contents/PlugIns/CaracolFileProvider.appex"
else
  echo "WARNING: $APPEX_SRC was not built; no File Provider extension."
fi

# Licence texts in the outer app's Resources (the app signature covers them).
LIC="$DEST/Contents/Resources/CaracolLicenses"
mkdir -p "$LIC"
for f in NOTICE.md GPL-3.0.txt Apache-2.0.txt LGPL-2.1.txt FUSE-T.txt; do
  [[ -s "$REPO/licenses/$f" ]] || die "licenses/$f is missing or empty."
done
cp "$REPO"/licenses/*.txt "$REPO"/licenses/*.md "$LIC/"
cp "$REPO/LICENSE" "$LIC/AGPL-3.0.txt"

# A distinct CFBundleVersion per build (app and extension): with the same version
# Launch Services may pick an older registered copy of the extension.
BUILD_VERSION="$(cut -d. -f3,4 <<<"$TAG").$(date -u +%y%m%d%H%M)"   # <build>.<patch>.<YYMMDDHHMM>: 3 integers
for p in "$DEST/Contents/Info.plist" "$DEST"/Contents/PlugIns/*.appex/Contents/Info.plist; do
  if [[ -f "$p" ]]; then /usr/libexec/PlistBuddy -c "Set :CFBundleVersion $BUILD_VERSION" "$p"; fi
done

# ------------------------------------------------------------------- sign ---
if (( NO_SIGN )); then
  echo "--no-sign: $DEST gets an ad-hoc signature only (the version stamp changed Info.plist)."
  codesign --force --deep --sign - "$DEST"
else
  "$REPO/scripts/sign.sh" "$DEST"
  # Only this copy's File Provider extension stays registered.
  "$REPO/scripts/register-appex.sh" "$DEST"
fi

# ------------------------------------------------------------------ tests ---
(( TESTS_BUILT )) || die "$DEST is packaged, but caracol_unittests did not build."
log "caracol_unittests"
( cd "$SRC" && "$OUT/caracol_unittests" ) || die "caracol_unittests failed ($DEST is packaged)."
log "Done: $DEST"
