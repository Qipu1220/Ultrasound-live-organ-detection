#!/usr/bin/env bash
# Tải Cast SDK 13.1.0 (linux aarch64, build cho ubuntu 22.04), xử lý ICU 70 khi chạy trên Ubuntu 24.04,
# kiểm tra thư viện phụ thuộc, build cast_smoke.
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
VER=13.1.0
ZIP="cast_sdk-${VER}-linux.aarch64-ubuntu_22.04.zip"
URL="https://github.com/clariusdev/cast/releases/download/v${VER}/${ZIP}"
SHA256="7b888677bdb9b5ed60746fa0ed44f73a98e6c6d1647073cbd6c1b707fd63a21f"
SDK="${HERE}/sdk/cast-${VER}-linux.aarch64"

# ICU 70 lấy từ Ubuntu 22.04 (jammy) arm64; SHA256 lấy từ index dists/jammy/main/binary-arm64/Packages.
ICU_DEB="libicu70_70.1-2_arm64.deb"
ICU_URL="http://ports.ubuntu.com/pool/main/i/icu/${ICU_DEB}"
ICU_SHA256="ac68372cf4a976e6a206858fd9b28c68e49d37d650b9b8653270038a6e7bc174"
ICU_DIR="${SDK}/icu70"

[[ "$(uname -m)" == "aarch64" ]] || { echo "Cần chạy trên máy aarch64 (DGX Spark), máy này là $(uname -m)"; exit 1; }

if [[ ! -f "${SDK}/libcast.so" ]]; then
  mkdir -p "${HERE}/sdk"
  echo "==> Tải ${ZIP}"
  curl -fL -o "${HERE}/sdk/${ZIP}" "${URL}"
  echo "${SHA256}  ${HERE}/sdk/${ZIP}" | sha256sum -c -
  mkdir -p "${SDK}"
  unzip -q -o "${HERE}/sdk/${ZIP}" -d "${SDK}"
fi

echo "==> OS: $(. /etc/os-release && echo "$PRETTY_NAME"), glibc $(ldd --version | head -1 | awk '{print $NF}')"

# --- ICU 70: Ubuntu 24.04 chỉ có ICU 74 → đóng gói ICU 70 cạnh libcast.so, không cài vào hệ thống ---
if ldd "${SDK}/libcast.so" | grep -q 'libicu.*not found'; then
  echo "==> Hệ thống không có ICU 70 → đóng gói vào ${ICU_DIR}"
  command -v patchelf >/dev/null || { echo "Cần patchelf: sudo apt install -y patchelf"; exit 1; }
  command -v dpkg-deb >/dev/null || { echo "Cần dpkg-deb"; exit 1; }

  TMP="$(mktemp -d)"
  trap 'rm -rf "${TMP}"' EXIT
  curl -fL -o "${TMP}/${ICU_DEB}" "${ICU_URL}"
  echo "${ICU_SHA256}  ${TMP}/${ICU_DEB}" | sha256sum -c -
  dpkg-deb -x "${TMP}/${ICU_DEB}" "${TMP}/x"

  mkdir -p "${ICU_DIR}"
  cp -a "${TMP}"/x/usr/lib/aarch64-linux-gnu/libicu*.so.70* "${ICU_DIR}/"
  for f in "${ICU_DIR}"/libicu*.so.70.*; do patchelf --set-rpath '$ORIGIN' "$f"; done
  # RUNPATH gốc của libcast.so là "libcast.so" (không dùng được) → trỏ sang thư mục ICU đi kèm.
  patchelf --set-rpath '$ORIGIN:$ORIGIN/icu70' "${SDK}/libcast.so"
  echo "    RUNPATH libcast.so = $(patchelf --print-rpath "${SDK}/libcast.so")"
fi

echo "==> Kiểm tra thư viện phụ thuộc của libcast.so"
if ldd "${SDK}/libcast.so" | grep "not found"; then
  echo
  echo "Thiếu thư viện ở trên. Cài bằng:"
  echo "  sudo apt install -y libglu1-mesa libopengl0 libegl1 libxkbcommon0 libfontconfig1 libdbus-1-3"
  exit 1
fi
ldd "${SDK}/libcast.so" | grep -E 'libicu|libcast' | sed 's/^/    /'
echo "    OK, đủ thư viện"

echo "==> Build cast_smoke"
gcc -O2 -Wall -o "${HERE}/cast_smoke" "${HERE}/cast_smoke.c" \
  -I"${SDK}" -L"${SDK}" -lcast -Wl,-rpath,"${SDK}" -lpthread
echo "    -> ${HERE}/cast_smoke"
ldd "${HERE}/cast_smoke" | grep -q "not found" && { echo "cast_smoke vẫn thiếu thư viện:"; ldd "${HERE}/cast_smoke" | grep "not found"; exit 1; }
echo "    OK"
