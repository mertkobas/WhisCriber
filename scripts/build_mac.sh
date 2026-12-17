#!/bin/bash
# Builds the Mac app (run on a Mac; GitHub does it in .github/workflows/mac.yml):
#   build/mac/WhisCriber.app
#   dist/WhisCriber-<version>-mac.dmg
# Needs: macOS with the Xcode command line tools, uv, curl.
set -euo pipefail
cd "$(dirname "$0")/.."
VERSION="$(sed -n 's/^version *= *"\(.*\)"/\1/p' pyproject.toml | head -1)"
BUNDLE="build/mac/WhisCriber.app"
RES="$BUNDLE/Contents/Resources"
echo "Building WhisCriber $VERSION for macOS"
rm -rf build/mac && mkdir -p "$BUNDLE/Contents/MacOS" "$RES/app/docs" dist

# 1. App code and the exact dependency lock (uv installs from it on first start)
cp -R src examples pyproject.toml uv.lock README.md THIRD_PARTY_NOTICES.md "$RES/app/"
for f in guide.html index.html style.css site.js demo.js demo.mp3 logo.svg img; do cp -R "docs/$f" "$RES/app/docs/"; done
find "$RES/app" -name __pycache__ -prune -exec rm -rf {} +
printf '%s' "$VERSION" >"$RES/app/VERSION"

# 2. uv for both kinds of Mac, joined into one file
UV_VERSION="$(uv --version | awk '{print $2}')"
for arch in aarch64 x86_64; do
  name="uv-$arch-apple-darwin"
  base="https://github.com/astral-sh/uv/releases/download/$UV_VERSION/$name.tar.gz"
  curl -fsSL --retry 3 -o "build/mac/$name.tar.gz" "$base"
  curl -fsSL --retry 3 -o "build/mac/$name.sha256" "$base.sha256"
  [ "$(shasum -a 256 "build/mac/$name.tar.gz" | cut -d' ' -f1)" = "$(cut -d' ' -f1 "build/mac/$name.sha256")" ] || { echo "uv download is damaged"; exit 1; }
  tar -xzf "build/mac/$name.tar.gz" -C build/mac
done
lipo -create build/mac/uv-aarch64-apple-darwin/uv build/mac/uv-x86_64-apple-darwin/uv -output "$RES/uv"
chmod 755 "$RES/uv"

# 3. Launcher, Info.plist, icon
cp packaging/mac/launcher.sh "$BUNDLE/Contents/MacOS/WhisCriber"
chmod 755 "$BUNDLE/Contents/MacOS/WhisCriber"
sed "s/@VERSION@/$VERSION/g" packaging/mac/Info.plist >"$BUNDLE/Contents/Info.plist"
ICONS="build/mac/whiscriber.iconset" && mkdir -p "$ICONS"
uv run --no-project --with pillow python - "$ICONS" <<'PY'
import sys
from PIL import Image, ImageDraw
S = 1024
img = Image.new("RGBA", (S, S), (0, 0, 0, 0)); d = ImageDraw.Draw(img)
d.rounded_rectangle((100, 100, 924, 924), radius=185, fill=(36, 88, 198, 255))
for i, h in enumerate((70, 130, 170, 110, 60)):  # sound-wave bars, as in the Windows icon
    k = 824 / 240; x = 100 + (44 + i * 34) * k
    d.rounded_rectangle((x, 512 - h * k / 2, x + 20 * k, 512 + h * k / 2), radius=10 * k, fill="white")
for s in (16, 32, 128, 256, 512):
    img.resize((s, s), Image.LANCZOS).save(f"{sys.argv[1]}/icon_{s}x{s}.png")
    img.resize((2 * s, 2 * s), Image.LANCZOS).save(f"{sys.argv[1]}/icon_{s}x{s}@2x.png")
PY
iconutil -c icns "$ICONS" -o "$RES/whiscriber.icns"
plutil -lint "$BUNDLE/Contents/Info.plist"

# 4. Sign. Without an Apple developer certificate this is only a local ("ad hoc") signature: people
#    confirm once, under System Settings > Privacy & Security, that they want to open the app.
xattr -cr "$BUNDLE"  # Finder information or similar on a file makes signing fail
set -x
codesign --force --sign "${MAC_SIGN_IDENTITY:--}" "$RES/uv"
codesign --force --sign "${MAC_SIGN_IDENTITY:--}" "$BUNDLE" 2>&1
codesign --verify --deep --verbose=2 "$BUNDLE" 2>&1
set +x

# 5. Disk image: the app next to the Applications folder
mkdir -p build/mac/dmg && cp -R "$BUNDLE" build/mac/dmg/ && ln -sf /Applications build/mac/dmg/Applications
DMG="dist/WhisCriber-$VERSION-mac.dmg"
rm -f "$DMG"
# hdiutil guesses the size of the image from the folder and often guesses too small
SIZE_MB=$(( $(du -sm build/mac/dmg | cut -f1) * 2 + 50 ))
for try in 1 2 3; do  # on build machines hdiutil sometimes reports "Resource busy" at first
  hdiutil create -volname "WhisCriber $VERSION" -srcfolder build/mac/dmg -size "${SIZE_MB}m" -ov -format UDZO "$DMG" && break
  [ "$try" = 3 ] && exit 1
  echo "hdiutil failed, trying again in 10 s"; sleep 10
done
ls -lh "$DMG"
