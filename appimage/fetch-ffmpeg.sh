#!/usr/bin/env bash
# Fetch the pinned FFmpeg 9.1 build that gets bundled into the AppImage.
#
# Source: FFmpeg-Builds (formerly BtbN/FFmpeg-Builds), release-branch build
# "n9.1" (FFmpeg's release/9.1 branch), LGPL variant. The binary is built with
# crosstool-NG against glibc 2.28, links its codec libraries (libmp3lame,
# libopus, libvorbis, …) statically and needs only glibc/libgcc_s at runtime.
#
# The tag is a month-end autobuild: FFmpeg-Builds prunes daily autobuilds after
# a couple of weeks but keeps the last one of each month, so this URL stays
# valid. To bump FFmpeg, pick a newer month-end tag, update FFMPEG_TAG,
# FFMPEG_BUILD and both sha256 values (from the release's checksums.sha256),
# and re-run the AppImage workflow.
#
# Usage: appimage/fetch-ffmpeg.sh DEST_DIR
#   Downloads, verifies the sha256, extracts into DEST_DIR, checks the binary
#   (version 9.1, required encoders, 9.1 native-AAC marker) and prints the
#   bin directory on stdout. All other output goes to stderr.
set -euo pipefail

FFMPEG_TAG="autobuild-2026-11-30-12-45"
FFMPEG_BUILD="n9.1-7-gb19b76de55"
FFMPEG_BASE="https://github.com/FFmpeg-Builds/FFmpeg-Builds/releases/download"
FFMPEG_SHA256_X86_64="bf268ec74d429d326b1aabcce78012d463f383ada0a2d1c438f9343a753cb1d6"
FFMPEG_SHA256_AARCH64="73e935cda863b75a3b6d7ff9e4ce69c6a07620de345f6bca4d4a1052ae011f34"

dest="${1:?usage: fetch-ffmpeg.sh DEST_DIR}"

case "${FFMPEG_ARCH:-$(uname -m)}" in
  x86_64|amd64)
    asset_arch=linux64
    sha256="$FFMPEG_SHA256_X86_64"
    ;;
  aarch64|arm64)
    asset_arch=linuxarm64
    sha256="$FFMPEG_SHA256_AARCH64"
    ;;
  *)
    echo "error: no pinned FFmpeg build for arch ${FFMPEG_ARCH:-$(uname -m)}" >&2
    exit 1
    ;;
esac

asset="ffmpeg-${FFMPEG_BUILD}-${asset_arch}-lgpl-9.1.tar.xz"
url="${FFMPEG_BASE}/${FFMPEG_TAG}/${asset}"

mkdir -p "$dest"
tarball="${dest}/${asset}"

echo "==> downloading ${url}" >&2
curl -fsSL --retry 4 --retry-delay 5 --retry-all-errors -o "$tarball" "$url"

echo "${sha256}  ${tarball}" | sha256sum -c - >&2

rm -rf "${dest}/ffmpeg"
mkdir -p "${dest}/ffmpeg"
tar -xJf "$tarball" -C "${dest}/ffmpeg" --strip-components=1
rm -f "$tarball"
bin="${dest}/ffmpeg/bin"
test -x "${bin}/ffmpeg"

# The binary runs on this host only when the arch matches (it always does in
# CI, where the runner arch is the matrix arch).
version_line="$("${bin}/ffmpeg" -version | head -1)"
if [[ ! "$version_line" =~ ^ffmpeg\ version\ n?9\.1([.-]|\ ) ]]; then
  echo "error: ${bin}/ffmpeg is not FFmpeg 9.1: ${version_line}" >&2
  exit 1
fi
encoders="$("${bin}/ffmpeg" -hide_banner -encoders)"
for enc in libmp3lame libopus libvorbis flac wavpack alac aac; do
  grep -Eq "^ A[.A-Z]{5} ${enc} " <<<"$encoders" \
    || { echo "error: pinned ffmpeg lacks the ${enc} encoder" >&2; exit 1; }
done
# aac_rc exists only with 9.1's native-AAC NMR coder (what the VBR presets use).
"${bin}/ffmpeg" -hide_banner -h encoder=aac 2>&1 | grep -q 'aac_rc' \
  || { echo "error: pinned ffmpeg's native aac has no aac_rc (not 9.1)" >&2; exit 1; }
echo "$version_line" >&2

printf '%s\n' "$bin"
