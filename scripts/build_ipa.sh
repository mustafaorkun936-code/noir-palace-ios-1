#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
if [[ "$(uname -s)" != Darwin ]] || ! command -v xcodebuild >/dev/null; then
  echo 'A macOS environment with Xcode is required. The source ZIP is not an IPA.' >&2
  exit 1
fi
if ! python3 -m pip show briefcase >/dev/null 2>&1; then
  echo 'Install the build dependency into a Python 3.13 environment: python3 -m pip install briefcase==0.4.8' >&2
  exit 1
fi
xcodebuild -version
xcodebuild -showsdks
# Generate the official BeeWare iOS Xcode template with the bundled interpreter.
# Use a clean project directory on each CI run; do not remove another project's build outputs.
if [[ ! -d build/noirpalace ]]; then
  briefcase create iOS --no-input
else
  briefcase update iOS -r --update-resources --no-input
fi
python3 scripts/prepare_xcode.py
project=$(sed -n '1p' build/np-xcode-target.txt)
scheme=$(sed -n '2p' build/np-xcode-target.txt)
# AltStore Classic performs the personal device signing later. This output is
# an unsigned device IPA, never a simulator build or a fabricated ZIP.
mkdir -p dist
out=$(mktemp -d "${TMPDIR:-/tmp}/np-ios.XXXXXX")
trap 'rm -rf "$out"' EXIT
xcodebuild -project "$project" -scheme "$scheme" -configuration Release \
  -destination 'generic/platform=iOS' -derivedDataPath "$out/Derived" \
  ARCHS=arm64 ONLY_ACTIVE_ARCH=NO CODE_SIGNING_ALLOWED=NO CODE_SIGNING_REQUIRED=NO CODE_SIGN_IDENTITY='' \
  build
app=$(find "$out/Derived/Build/Products/Release-iphoneos" -maxdepth 1 -type d -name '*.app' -print)
if [[ -z "$app" || "$app" == *$'\n'* ]]; then echo 'Expected exactly one iPhone device app' >&2; exit 1; fi
mkdir -p "$out/package/Payload"
ditto "$app" "$out/package/Payload/$(basename "$app")"
ipa="$PWD/dist/NOIR_PALACE_iPhone.ipa"
# Build a fresh archive so stale files cannot survive a rebuild.
rm -f "$ipa"
(cd "$out/package" && /usr/bin/zip -qry "$ipa" Payload)
python3 scripts/verify_ipa.py "$ipa"
shasum -a 256 "$ipa" > "$ipa.sha256"
echo "Output: $ipa (personal signing still required through AltStore Classic)"
