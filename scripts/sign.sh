#!/bin/bash
# sign.sh: sign a built Caracol.app (any product name: the names come from the
# app's CFBundleExecutable).
#
#   scripts/sign.sh path/to/Caracol.app
#
# Reads caracol.conf:
#   TEAM_ID       Apple team ID. Empty: ad-hoc signature (codesign -s -). An ad-hoc
#                 app runs, but Touch ID passkeys do not work and TabFS on File
#                 Provider says "needs a signed build".
#   BUNDLE_ID     bundle ID the app was built with (BRANDING; build.sh writes it)
#   SIGN_PROFILE  .provisionprofile; default: the newest wildcard (TEAM_ID.*) profile
#                 that Xcode has downloaded
# The identity is the valid keychain identity whose certificate is in the profile,
# picked by SHA-1 hash.
#
# The app must have been built with the same team and bundle ID in BRANDING,
# because Chromium hard-codes the keychain group "<team>.<bundle>.webauthn".
#
# File Provider extension: each Contents/PlugIns/*.appex is signed before the app,
# sandboxed, in the app group <team>.<bundle>, with hardened runtime and never
# get-task-allow. Browser and extension check each other's signature on their XPC
# connection (team and identifier), so both need this team's signature. Its App ID
# <team>.<bundle>.FileProvider needs the wildcard (Team) provisioning profile.
#
# relate and the local model are dylibs in the framework's Libraries/
# (librelate_ffi, libcaracol_llm); they are signed with the other dylibs, before
# the framework (library validation also covers dlopen).
source "$(dirname "$0")/common.sh"
APP="${1:?usage: sign.sh <Product>.app}"
[[ -d "$APP" ]] || die "No app at $APP."

if [[ -z "$TEAM_ID" ]]; then
  echo "TEAM_ID is empty: ad-hoc signature (no Touch ID passkeys, no File Provider)."
  codesign --force --deep --sign - "$APP"
  codesign --verify --deep --strict "$APP" || die "Signature verification failed."
  echo "Signed (ad-hoc): $APP"
  exit 0
fi
SIGN_TEAM_ID="$TEAM_ID"; SIGN_BUNDLE_ID="$BUNDLE_ID"

APP_BUNDLE_ID="$(/usr/libexec/PlistBuddy -c 'Print :CFBundleIdentifier' "$APP/Contents/Info.plist")"
[[ "$APP_BUNDLE_ID" == "$SIGN_BUNDLE_ID" ]] ||
  die "App bundle ID is $APP_BUNDLE_ID but BUNDLE_ID is $SIGN_BUNDLE_ID. Build again with this caracol.conf."

profile_field() { # profile_field <file> <plistbuddy key>
  security cms -D -i "$1" 2>/dev/null > "$TMPD/p.plist" &&
    /usr/libexec/PlistBuddy -c "Print $2" "$TMPD/p.plist" 2>/dev/null
}
TMPD="$(mktemp -d)"; trap 'rm -rf "$TMPD"' EXIT
APPEXES=()
for x in "$APP/Contents/PlugIns/"*.appex; do [[ -d "$x" ]] && APPEXES+=("$x"); done

if [[ -z "$SIGN_PROFILE" ]]; then
  while IFS= read -r p; do
    appid="$(profile_field "$p" ':Entitlements:com.apple.application-identifier')"
    # Exact App ID, or a wildcard one (Xcode's "Team Provisioning Profile"). An
    # extension's own App ID is covered only by the wildcard one.
    if [[ ( "$appid" == "$SIGN_TEAM_ID.$SIGN_BUNDLE_ID" && ${#APPEXES[@]} -eq 0 ) || "$appid" == "$SIGN_TEAM_ID.*" ]]; then
      exp="$(profile_field "$p" ':ExpirationDate')"
      [[ -n "$exp" ]] && (( $(date -j -f '%a %b %d %T %Z %Y' "$exp" +%s 2>/dev/null || echo 9999999999) < $(date +%s) )) && continue
      SIGN_PROFILE="$p"; break
    fi
  done < <(ls -t "$HOME/Library/Developer/Xcode/UserData/Provisioning Profiles/"*.provisionprofile 2>/dev/null)
  [[ -n "$SIGN_PROFILE" ]] || die "No provisioning profile for $SIGN_TEAM_ID.$SIGN_BUNDLE_ID. See README.md, Signing."
fi
if (( ${#APPEXES[@]} )) && [[ "$(profile_field "$SIGN_PROFILE" ':Entitlements:com.apple.application-identifier')" != "$SIGN_TEAM_ID.*" ]]; then
  die "$SIGN_PROFILE is not the wildcard ($SIGN_TEAM_ID.*) profile; the File Provider extension needs it. See README.md, Signing."
fi

# Sign by SHA-1 hash, never by name: two certificates can share one name. Take a
# valid keychain identity whose certificate is in the profile's
# DeveloperCertificates; if several, the one that expires last.
security cms -D -i "$SIGN_PROFILE" > "$TMPD/profile.plist" 2>/dev/null || die "Cannot decode $SIGN_PROFILE."
SIGN_IDENTITY="$(security find-identity -v -p codesigning | awk 'length($2) == 40 && $2 ~ /^[0-9A-F]+$/ {print $2}' |
  /usr/bin/python3 -c '
import datetime, hashlib, plistlib, subprocess, sys
valid = set(sys.stdin.read().split())
best = None
for der in plistlib.load(open(sys.argv[1], "rb")).get("DeveloperCertificates", []):
    sha1 = hashlib.sha1(der).hexdigest().upper()
    if sha1 not in valid:
        continue
    end = subprocess.run(["openssl", "x509", "-inform", "DER", "-noout", "-enddate"], input=der,
                         capture_output=True, check=True).stdout.decode().strip().split("=", 1)[1]
    end = datetime.datetime.strptime(end, "%b %d %H:%M:%S %Y %Z")
    if best is None or end > best[0]:
        best = (end, sha1)
print(best[1] if best else "")
' "$TMPD/profile.plist")"
[[ -n "$SIGN_IDENTITY" ]] || die "No valid signing identity in the keychain matches a certificate in $SIGN_PROFILE. Open Xcode > Settings > Accounts."
echo "Identity : $SIGN_IDENTITY ($(security find-identity -v -p codesigning | awk -v h="$SIGN_IDENTITY" -F'"' 'index($0, h) {print $2}'))"
echo "Profile  : $SIGN_PROFILE ($(profile_field "$SIGN_PROFILE" ':Name'))"

# Entitlements for the main executable: Chromium's defaults plus the keychain
# group the Touch ID authenticator checks for.
GROUP_PREFIX="$SIGN_TEAM_ID.$SIGN_BUNDLE_ID"
cat > "$TMPD/app.entitlements" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>com.apple.application-identifier</key><string>$GROUP_PREFIX</string>
  <key>com.apple.developer.team-identifier</key><string>$SIGN_TEAM_ID</string>
  <key>keychain-access-groups</key>
  <array>
    <string>$GROUP_PREFIX.webauthn</string>
    <string>$GROUP_PREFIX.webauthn-uvk</string>
  </array>
  <key>com.apple.security.application-groups</key>
  <array><string>$GROUP_PREFIX</string></array>
  <key>com.apple.security.device.audio-input</key><true/>
  <key>com.apple.security.device.bluetooth</key><true/>
  <key>com.apple.security.device.camera</key><true/>
  <key>com.apple.security.device.print</key><true/>
  <key>com.apple.security.device.usb</key><true/>
  <key>com.apple.security.personal-information.location</key><true/>
  <key>com.apple.security.personal-information.photos-library</key><true/>
</dict>
</plist>
EOF
# The File Provider extension: sandboxed, the app group, its own App ID. No
# get-task-allow.
cat > "$TMPD/appex.entitlements" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>com.apple.security.app-sandbox</key><true/>
  <key>com.apple.security.application-groups</key>
  <array><string>$GROUP_PREFIX</string></array>
  <key>com.apple.application-identifier</key><string>$GROUP_PREFIX.FileProvider</string>
  <key>com.apple.developer.team-identifier</key><string>$SIGN_TEAM_ID</string>
</dict>
</plist>
EOF

sign() { codesign --force --timestamp=none --sign "$SIGN_IDENTITY" "$@"; }

# Inside-out: dylibs (Libraries/ included) and loose Mach-O files, helper apps, the
# framework, the extension, then the app.
PRODUCT="$(/usr/libexec/PlistBuddy -c 'Print :CFBundleExecutable' "$APP/Contents/Info.plist")"
FW="$APP/Contents/Frameworks/$PRODUCT Framework.framework"
VER_DIR="$(cd "$FW/Versions/Current" && pwd -P)"
find "$VER_DIR" -type f \( -name '*.dylib' -o -name '*.so' \) -print0 | while IFS= read -r -d '' f; do sign "$f"; done
for f in "$VER_DIR/Helpers/"*; do
  [[ -d "$f" && "$f" == *.app ]] && continue
  [[ -f "$f" ]] && file -b "$f" | grep -q Mach-O && sign "$f"
done
for h in "$VER_DIR/Helpers/"*.app; do sign "$h"; done
# Any other nested bundles (e.g. .bundle / .framework inside the framework).
find "$VER_DIR" -mindepth 2 \( -name '*.framework' -o -name '*.bundle' \) -prune -print0 2>/dev/null |
  while IFS= read -r -d '' b; do sign "$b"; done
sign "$FW"
find "$APP/Contents/Frameworks" -mindepth 1 -maxdepth 1 -name '*.framework' ! -path "$FW" -print0 |
  while IFS= read -r -d '' b; do sign "$b"; done

for x in ${APPEXES[@]+"${APPEXES[@]}"}; do
  xid="$(/usr/libexec/PlistBuddy -c 'Print :CFBundleIdentifier' "$x/Contents/Info.plist")"
  [[ "$xid" == "$SIGN_BUNDLE_ID.FileProvider" ]] ||
    die "$x has bundle ID $xid; expected $SIGN_BUNDLE_ID.FileProvider."
  cp "$SIGN_PROFILE" "$x/Contents/embedded.provisionprofile"
  sign --options runtime --entitlements "$TMPD/appex.entitlements" "$x"
done

cp "$SIGN_PROFILE" "$APP/Contents/embedded.provisionprofile"
sign --entitlements "$TMPD/app.entitlements" "$APP"

codesign --verify --deep --strict "$APP" || die "Signature verification failed."
echo "Signed: $APP"
codesign -d --entitlements :- "$APP" 2>/dev/null | grep -A3 keychain-access-groups | grep string
for x in ${APPEXES[@]+"${APPEXES[@]}"}; do
  echo "Extension: $x"
  codesign -d --entitlements :- "$x" 2>/dev/null | grep -E '<key>|<string>' | sed 's/^[[:space:]]*/  /'
done
