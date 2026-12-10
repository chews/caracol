#!/bin/bash
# make-icons.sh — rebuild every Caracol icon file from one square source PNG.
#
#   branding/make-icons.sh [source.png]     (default: caracol-icon-source.png)
#
# Writes into branding/out/chrome/app/theme/ (same paths and pixel sizes as the
# stock Chromium files). To use them: copy branding/out/chrome over the Chromium
# tree on branch caracol, amend the "Caracol branding" commit, then run
# scripts/export-patches.sh.
#   chromium/mac/app.icns            CFBundleIconFile of the app and the alert helpers
#   chromium/mac/Assets.car          CFBundleIconName "AppIcon" (macOS 26 Icon Composer
#                                    icon + bitmaps for older macOS) and "Icon" (the
#                                    document badge), compiled with Chromium's own
#                                    tools/mac/icons/compile_car.py
#   chromium/product_logo_{16,24,48,64,128,256}.png              in-product logos
#   default_{100,200}_percent/chromium/product_logo_{16,32}.png  in-product logos
# Needs: Xcode (swiftc, actool), sips, iconutil, a Chromium tree (STOCK, default
# CHROMIUM_SRC from caracol.conf; read only).
# A better source later (1024 px or larger) is the same command.
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
REPO="$(cd "$HERE/.." && pwd)"
# shellcheck disable=SC1091
[[ -z "${STOCK:-}" && -f "$REPO/caracol.conf" ]] && STOCK="$(source "$REPO/caracol.conf"; echo "${CHROMIUM_SRC:-}")"
STOCK="${STOCK:-$HOME/chromium/src}"
SOURCE="${1:-$HERE/caracol-icon-source.png}"
THEME="$HERE/out/chrome/app/theme"
STOCK_THEME="$STOCK/chrome/app/theme"

die() { echo "ERROR: $*" >&2; exit 1; }
[[ -f "$SOURCE" ]] || die "no source $SOURCE"
[[ -f "$STOCK/tools/mac/icons/compile_car.py" ]] || die "stock tree not found at $STOCK"

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

# 1. Three 1024 px masters: fullbleed.png, badge.png, appicon.png.
xcrun swiftc -O -o "$TMP/render" "$HERE/render-icon.swift"
"$TMP/render" "$SOURCE" "$TMP"

png() {  # png <master> <size> <out>
  mkdir -p "$(dirname "$3")"
  sips -s format png -z "$2" "$2" "$TMP/$1" --out "$3" >/dev/null
}

# 2. Asset catalog sources, laid out like the stock ones.
XC="$TMP/cat/Assets.xcassets"
mkdir -p "$XC/AppIcon.appiconset" "$XC/Icon.iconset"
cp "$STOCK_THEME/chromium/mac/Assets.xcassets/Contents.json" "$XC/"
cp "$STOCK_THEME/chromium/mac/Assets.xcassets/AppIcon.appiconset/Contents.json" "$XC/AppIcon.appiconset/"
for s in 16 32 64 128 256 512 1024; do
  png appicon.png "$s" "$XC/AppIcon.appiconset/appicon_$s.png"
done
png badge.png 256 "$XC/Icon.iconset/icon_256x256.png"
png badge.png 512 "$XC/Icon.iconset/icon_256x256@2x.png"

# macOS 26 icon: one flat layer; macOS draws the shape, edge and shadow.
ICON="$TMP/cat/AppIcon.icon"
mkdir -p "$ICON/Assets"
cp "$TMP/fullbleed.png" "$ICON/Assets/caracol.png"
cat > "$ICON/icon.json" <<'EOF'
{
  "groups" : [
    {
      "layers" : [
        {
          "glass" : false,
          "image-name" : "caracol.png",
          "name" : "caracol"
        }
      ],
      "shadow" : {
        "kind" : "none",
        "opacity" : 0.5
      },
      "specular" : false,
      "translucency" : {
        "enabled" : false,
        "value" : 0.5
      }
    }
  ],
  "supported-platforms" : {
    "squares" : "shared"
  }
}
EOF

# 3. Assets.car with Chromium's own compiler wrapper (it writes next to the
#    .xcassets, i.e. into $TMP/cat).
python3 "$STOCK/tools/mac/icons/compile_car.py" "$XC" >/dev/null
[[ -s "$TMP/cat/Assets.car" ]] || die "compile_car.py made no Assets.car"
mkdir -p "$THEME/chromium/mac"
cp "$TMP/cat/Assets.car" "$THEME/chromium/mac/Assets.car"

# 4. app.icns with the same four entries as the stock file.
IS="$TMP/app.iconset"
png appicon.png 16 "$IS/icon_16x16.png"
png appicon.png 32 "$IS/icon_16x16@2x.png"
png appicon.png 128 "$IS/icon_128x128.png"
png appicon.png 256 "$IS/icon_128x128@2x.png"
iconutil -c icns -o "$THEME/chromium/mac/app.icns" "$IS"

# 5. In-product logos (the rounded square without margin).
for s in 16 24 48 64 128 256; do
  png badge.png "$s" "$THEME/chromium/product_logo_$s.png"
done
png badge.png 16 "$THEME/default_100_percent/chromium/product_logo_16.png"
png badge.png 32 "$THEME/default_100_percent/chromium/product_logo_32.png"
png badge.png 32 "$THEME/default_200_percent/chromium/product_logo_16.png"
png badge.png 64 "$THEME/default_200_percent/chromium/product_logo_32.png"

# 6. Checks: every PNG has the stock file's pixel size; app.icns round-trips
#    with the stock entry list; Assets.car has AppIcon and Icon.
size() { sips -g pixelWidth -g pixelHeight "$1" | awk '/pixel/{printf "%s ", $2}'; }
fail=0
while IFS= read -r f; do
  rel="${f#$THEME/}"
  [[ "$(size "$f")" == "$(size "$STOCK_THEME/$rel")" ]] ||
    { echo "size mismatch: $rel $(size "$f") vs stock $(size "$STOCK_THEME/$rel")"; fail=1; }
done < <(find "$THEME" -name '*.png')
iconutil -c iconset -o "$TMP/new.iconset" "$THEME/chromium/mac/app.icns"
iconutil -c iconset -o "$TMP/old.iconset" "$STOCK_THEME/chromium/mac/app.icns"
[[ "$(ls "$TMP/new.iconset")" == "$(ls "$TMP/old.iconset")" ]] ||
  { echo "app.icns entries differ from stock"; fail=1; }
for name in AppIcon Icon; do
  xcrun assetutil --info "$THEME/chromium/mac/Assets.car" | grep -q "\"Name\" : \"$name\"" ||
    { echo "Assets.car has no $name"; fail=1; }
done
(( fail == 0 )) || die "checks failed"
echo "OK: icons written to $THEME"
