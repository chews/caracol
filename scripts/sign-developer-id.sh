#!/bin/bash
# sign-developer-id.sh: sign a built Caracol.app for distribution outside the App
# Store, then (optional) notarize and staple it. The result starts on any Mac.
#
#   scripts/sign-developer-id.sh path/to/Caracol.app
#
# Environment:
#   DEVELOPER_ID    identity name prefix (default "Developer ID Application")
#   NOTARY_PROFILE  notarytool keychain profile; empty: sign only
#
# Differences from sign.sh (development signature with a provisioning profile):
# hardened runtime and a secure timestamp on all code, no provisioning profile,
# so no entitlement that needs one: Touch ID passkeys (keychain group) are off.
# The app group <team>.<bundle> stays (a team-prefixed group needs no profile).
set -euo pipefail
APP="${1:?usage: sign-developer-id.sh <Product>.app}"
die() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }
[[ -d "$APP" ]] || die "No app at $APP."

NAME="${DEVELOPER_ID:-Developer ID Application}"
# By SHA-1 hash, never by name: two certificates can share one name.
IDENTITY="$(security find-identity -v -p codesigning | awk -v n="\"$NAME" 'index($0, n) {print $2; exit}')"
[[ -n "$IDENTITY" ]] || die "No valid \"$NAME\" identity in the keychain."
TEAM="$(security find-identity -v -p codesigning | awk -v h="$IDENTITY" 'index($0, h)' | sed -E 's/.*\(([A-Z0-9]{10})\)".*/\1/')"
BUNDLE_ID="$(/usr/libexec/PlistBuddy -c 'Print :CFBundleIdentifier' "$APP/Contents/Info.plist")"
PRODUCT="$(/usr/libexec/PlistBuddy -c 'Print :CFBundleExecutable' "$APP/Contents/Info.plist")"
echo "Identity : $NAME, team $TEAM; bundle $BUNDLE_ID"

TMPD="$(mktemp -d)"; trap 'rm -rf "$TMPD"' EXIT
plist() { # plist <file> <dict body>
  printf '<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n<plist version="1.0"><dict>%s</dict></plist>\n' "$2" > "$1"
}
GROUP="<key>com.apple.security.application-groups</key><array><string>$TEAM.$BUNDLE_ID</string></array>"
plist "$TMPD/app.plist" "$GROUP$(for e in device.audio-input device.bluetooth device.camera device.print device.usb personal-information.location personal-information.photos-library; do printf '<key>com.apple.security.%s</key><true/>' "$e"; done)"
plist "$TMPD/jit.plist" '<key>com.apple.security.cs.allow-jit</key><true/>'
plist "$TMPD/appex.plist" "<key>com.apple.security.app-sandbox</key><true/>$GROUP"

sign() { codesign --force --options runtime --timestamp --sign "$IDENTITY" "$@"; }

# Inside-out: dylibs and loose Mach-O files, helper apps, frameworks, the
# extension, then the app.
FW="$APP/Contents/Frameworks/$PRODUCT Framework.framework"
VER_DIR="$(cd "$FW/Versions/Current" && pwd -P)"
find "$VER_DIR" -type f \( -name '*.dylib' -o -name '*.so' \) -print0 | while IFS= read -r -d '' f; do sign "$f"; done
for f in "$VER_DIR/Helpers/"*; do
  [[ -f "$f" ]] && file -b "$f" | grep -q Mach-O && sign "$f"
done
for h in "$VER_DIR/Helpers/"*.app; do
  case "$h" in
    # Also the "(Aperitif Renderer)" and "(Aperitif GPU)" variants: V8 needs JIT.
    *"Renderer).app"|*"GPU).app") sign --entitlements "$TMPD/jit.plist" "$h" ;;
    *) sign "$h" ;;
  esac
done
find "$VER_DIR" -mindepth 2 \( -name '*.framework' -o -name '*.bundle' \) -prune -print0 2>/dev/null |
  while IFS= read -r -d '' b; do sign "$b"; done
sign "$FW"
find "$APP/Contents/Frameworks" -mindepth 1 -maxdepth 1 -name '*.framework' ! -path "$FW" -print0 |
  while IFS= read -r -d '' b; do sign "$b"; done
for x in "$APP/Contents/PlugIns/"*.appex; do
  [[ -d "$x" ]] || continue
  rm -f "$x/Contents/embedded.provisionprofile"
  sign --entitlements "$TMPD/appex.plist" "$x"
done
rm -f "$APP/Contents/embedded.provisionprofile"
sign --entitlements "$TMPD/app.plist" "$APP"
codesign --verify --deep --strict "$APP" || die "Signature verification failed."
echo "Signed (Developer ID): $APP"

[[ -n "${NOTARY_PROFILE:-}" ]] || exit 0
ZIP="$TMPD/$PRODUCT.zip"
ditto -c -k --sequesterRsrc --keepParent "$APP" "$ZIP"
xcrun notarytool submit "$ZIP" --keychain-profile "$NOTARY_PROFILE" --wait | tee "$TMPD/notary.log"
grep -q 'status: Accepted' "$TMPD/notary.log" ||
  die "Notarization was not accepted. Log: xcrun notarytool log <id> --keychain-profile $NOTARY_PROFILE"
xcrun stapler staple "$APP"
xcrun stapler validate "$APP"
echo "Notarized and stapled: $APP"
