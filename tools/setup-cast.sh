#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
SDK_ROOT="$ROOT/third_party/clarius-cast"
case "$(uname -s)-$(uname -m)" in
 Darwin-arm64) TARGET=macos-arm64; ASSET=macos.arm64; SHA=58a80a92cf1d7591a0a2b61458cc59b3aad0a3c7a1e9a73c1b6a1fd34786864b ;;
 Linux-aarch64)
   "$ROOT/tools/cast-smoke/build.sh"
   mkdir -p "$SDK_ROOT/linux-aarch64"
   cp -a "$ROOT/tools/cast-smoke/sdk/cast-13.1.0-linux.aarch64/." "$SDK_ROOT/linux-aarch64/"
   echo 'PASS Cast SDK 13.1.0 Linux + ICU staged'; exit 0 ;;
 *) echo 'FAIL: supported platforms: macOS arm64 and Linux aarch64'; exit 1 ;;
esac
TMP_CAST="$(mktemp -d)"
trap 'rm -rf "$TMP_CAST"' EXIT
curl -fL --retry 3 "https://github.com/clariusdev/cast/releases/download/v13.1.0/cast_sdk-13.1.0-${ASSET}.zip" -o "$TMP_CAST/sdk.zip"
echo "$SHA  $TMP_CAST/sdk.zip" | shasum -a 256 -c -
mkdir -p "$SDK_ROOT/$TARGET"
unzip -qo "$TMP_CAST/sdk.zip" -d "$SDK_ROOT/$TARGET"
echo 'PASS Cast SDK 13.1.0 staged'
