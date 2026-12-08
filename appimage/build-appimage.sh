#!/usr/bin/env bash
# Build a portable ready2rip AppImage (x86_64 or aarch64).
#
# Usage (from repo root):
#   ./appimage/build-appimage.sh
#
# Output:
#   dist/ready2rip-VERSION-<arch>.AppImage
#
# Build-host requirements:
#   python3 (>=3.11), pip, meson, ninja, gcc, curl
#   PyGObject + GTK 4 + libadwaita (bundled into the image)
#   cd-paranoia (libcdio-paranoia), ffmpeg (every encoder; bundled)
#
# Preferred build host: Ubuntu 26.04 (glibc 2.43). Set GNOME_PREFIX to a prefix
# from appimage/build-gnome-prefix.sh so GLib/GTK/Adw stay pinned and portable.
# Override the interpreter with PYTHON=python3 (resolute) or python3.12+.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

APP_ID="io.github.gnostiko.ready2rip"
APP_NAME="ready2rip"
VERSION="$(grep -E "version: '" meson.build | head -1 | sed -E "s/.*version: '([^']+)'.*/\1/")"
ARCH="$(uname -m)"
case "$ARCH" in
  x86_64) MULTIARCH_LIB="x86_64-linux-gnu" ;;
  aarch64) MULTIARCH_LIB="aarch64-linux-gnu" ;;
  *)
    echo "error: unsupported architecture ${ARCH} (need x86_64 or aarch64)" >&2
    exit 1
    ;;
esac
APPDIR="${ROOT}/build-appimage/AppDir"
DIST="${ROOT}/dist"
TOOLS="${ROOT}/.tools"
OUT_NAME="${APP_NAME}-${VERSION}-${ARCH}.AppImage"
PYTHON="${PYTHON:-python3}"
GNOME_PREFIX="${GNOME_PREFIX:-}"

if [ -n "$GNOME_PREFIX" ]; then
  export PATH="${GNOME_PREFIX}/bin:${PATH}"
  export PKG_CONFIG_PATH="${GNOME_PREFIX}/lib/pkgconfig:${GNOME_PREFIX}/lib/${MULTIARCH_LIB}/pkgconfig:${PKG_CONFIG_PATH:-}"
  export LD_LIBRARY_PATH="${GNOME_PREFIX}/lib:${GNOME_PREFIX}/lib/${MULTIARCH_LIB}:${LD_LIBRARY_PATH:-}"
  export GI_TYPELIB_PATH="${GNOME_PREFIX}/lib/girepository-1.0:${GNOME_PREFIX}/lib/${MULTIARCH_LIB}/girepository-1.0:${GI_TYPELIB_PATH:-}"
  export XDG_DATA_DIRS="${GNOME_PREFIX}/share:${XDG_DATA_DIRS:-/usr/share}"
  echo "==> using GNOME_PREFIX=${GNOME_PREFIX}"
fi

# GitHub Releases update info (AppImageUpdate / Gear Lever / appimageupdatetool).
# Format: gh-releases-zsync|<owner>|<repo>|<tag>|<zsync asset name>
# Override with GITHUB_REPOSITORY=owner/repo when building from CI.
GH_REPO="${GITHUB_REPOSITORY:-gnostiko/ready2rip}"
GH_OWNER="${GH_REPO%%/*}"
GH_NAME="${GH_REPO#*/}"
# Wildcard matches versioned assets on the release (Gear Lever uses fnmatch).
ZSYNC_ASSET="${APP_NAME}-*-${ARCH}.AppImage.zsync"
UPDATE_INFORMATION="gh-releases-zsync|${GH_OWNER}|${GH_NAME}|latest|${ZSYNC_ASSET}"
export UPDATE_INFORMATION
export UPD_INFO="${UPDATE_INFORMATION}"

mkdir -p "$TOOLS" "$DIST"

echo "==> ready2rip AppImage ${VERSION} (${ARCH})"
echo "    AppDir: ${APPDIR}"
echo "    Update: ${UPDATE_INFORMATION}"

need() {
  if ! command -v "$1" >/dev/null 2>&1; then
    echo "error: missing required tool: $1" >&2
    exit 1
  fi
}

# Same hicolor tree Flatpak gets via Meson, plus AppDir-root PNG for .DirIcon.
# Call after meson install, after linuxdeploy, and before appimagetool so nothing
# can leave the AppImage with a partial icon set.
install_app_icons() {
  local src="${ROOT}/data/icons/hicolor"
  local dest="${APPDIR}/usr/share/icons/hicolor"
  local icon_png="${src}/256x256/apps/${APP_ID}.png"
  local icon_svg="${src}/scalable/apps/${APP_ID}.svg"
  local icon_sym="${src}/symbolic/apps/${APP_ID}-symbolic.svg"

  if [ ! -d "$src" ]; then
    echo "error: missing icon source tree: ${src}" >&2
    exit 1
  fi
  for required in "$icon_png" "$icon_svg" "$icon_sym"; do
    if [ ! -f "$required" ]; then
      echo "error: missing required icon: ${required}" >&2
      exit 1
    fi
  done

  mkdir -p "${APPDIR}/usr/share/icons"
  rm -rf "$dest"
  cp -a "$src" "$dest"

  # Raster at AppDir root (Icon= name) — appimagetool embeds .DirIcon from PNG only.
  cp -f "$icon_png" "${APPDIR}/${APP_ID}.png"
  cp -f "$icon_svg" "${APPDIR}/${APP_ID}.svg"

  if command -v gtk-update-icon-cache >/dev/null 2>&1; then
    gtk-update-icon-cache -q -t -f "$dest" >/dev/null 2>&1 || true
  fi
}

if ! command -v "$PYTHON" >/dev/null 2>&1; then
  echo "error: missing Python interpreter: ${PYTHON}" >&2
  exit 1
fi
need meson
need ninja
need gcc
need curl
if ! "$PYTHON" -m pip --version >/dev/null 2>&1; then
  echo "error: ${PYTHON} has no pip module" >&2
  exit 1
fi
echo "    python: $("$PYTHON" -c 'import sys; print(sys.version.split()[0])') ($PYTHON)"
if ! command -v zsyncmake >/dev/null 2>&1; then
  echo "warning: zsyncmake not found — install package 'zsync' for Gear Lever delta updates" >&2
  echo "         (update info is still embedded; manual Gear Lever GitHub URL works either way)" >&2
fi

# ---------------------------------------------------------------------------
# Packaging tools
# ---------------------------------------------------------------------------
download() {
  local url="$1" dest="$2"
  if [ -x "$dest" ]; then
    return 0
  fi
  echo "==> downloading $(basename "$dest")"
  curl -fL --retry 3 -o "${dest}.partial" "$url"
  mv "${dest}.partial" "$dest"
  chmod +x "$dest"
}

download \
  "https://github.com/linuxdeploy/linuxdeploy/releases/download/continuous/linuxdeploy-${ARCH}.AppImage" \
  "${TOOLS}/linuxdeploy"
download \
  "https://github.com/linuxdeploy/linuxdeploy-plugin-gtk/raw/master/linuxdeploy-plugin-gtk.sh" \
  "${TOOLS}/linuxdeploy-plugin-gtk.sh"
download \
  "https://github.com/AppImage/appimagetool/releases/download/continuous/appimagetool-${ARCH}.AppImage" \
  "${TOOLS}/appimagetool"

# Build-tool only (do not leak into the final AppImage runtime).
export APPIMAGE_EXTRACT_AND_RUN=1

# ---------------------------------------------------------------------------
# Meson install into AppDir
# ---------------------------------------------------------------------------
echo "==> meson install → AppDir"
rm -rf "$APPDIR"
mkdir -p "$APPDIR"
BUILD_DIR="${ROOT}/build-appimage/meson"
rm -rf "$BUILD_DIR"
meson setup "$BUILD_DIR" --prefix=/usr
DESTDIR="$APPDIR" meson install -C "$BUILD_DIR"

if [ ! -d "${APPDIR}/usr" ]; then
  echo "error: expected ${APPDIR}/usr after meson install" >&2
  exit 1
fi

# Drop bytecode trees (Meson may still copy nested __pycache__)
find "$APPDIR" -type d -name '__pycache__' -prune -exec rm -rf {} + 2>/dev/null || true

mkdir -p "${APPDIR}/usr/bin" \
  "${APPDIR}/usr/lib" \
  "${APPDIR}/usr/lib/girepository-1.0" \
  "${APPDIR}/usr/lib/python3/site-packages" \
  "${APPDIR}/usr/share/applications" \
  "${APPDIR}/usr/share/glib-2.0/schemas"

# ---------------------------------------------------------------------------
# Python deps
# ---------------------------------------------------------------------------
echo "==> pip install mutagen pillow"
"$PYTHON" -m pip install --upgrade --no-compile \
  --target="${APPDIR}/usr/lib/python3/site-packages" \
  "mutagen>=1.47" \
  "pillow>=10.0.0"

# ---------------------------------------------------------------------------
# Bundle PyGObject (gi) from the build host
# ---------------------------------------------------------------------------
echo "==> bundling PyGObject (gi)"
"$PYTHON" - "$APPDIR" <<'PY'
import shutil
import sys
from pathlib import Path

appdir = Path(sys.argv[1])
try:
    import gi
except ImportError as exc:
    print(f"error: PyGObject (gi) not installed on build host: {exc}", file=sys.stderr)
    sys.exit(1)

src_root = Path(gi.__file__).resolve().parent  # .../site-packages/gi
site = src_root.parent
dest_site = appdir / "usr/lib/python3/site-packages"
dest_site.mkdir(parents=True, exist_ok=True)

dst_gi = dest_site / "gi"
if dst_gi.exists():
    shutil.rmtree(dst_gi)
shutil.copytree(src_root, dst_gi, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
print(f"    gi → {dst_gi}")

for extra in ("pygtkcompat",):
    src = site / extra
    if src.is_dir():
        dst = dest_site / extra
        if dst.exists():
            shutil.rmtree(dst)
        shutil.copytree(src, dst, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        print(f"    {extra} → {dst}")
PY

# ---------------------------------------------------------------------------
# Bundle GI typelibs required at runtime
# ---------------------------------------------------------------------------
echo "==> bundling GObject Introspection typelibs"
# When GNOME_PREFIX is set, GLib/Gio typelibs MUST come from that prefix so they
# match the bundled libgio. On Ubuntu 26.04+ build-gnome-prefix.sh stages the
# host typelibs there (GLib owns them; jammy hosts still rebuild).
PREFIX_TYPELIB_DIRS=()
SYSTEM_TYPELIB_DIRS=()
for d in \
  ${GNOME_PREFIX:+"${GNOME_PREFIX}/lib/girepository-1.0"} \
  ${GNOME_PREFIX:+"${GNOME_PREFIX}/lib/${MULTIARCH_LIB}/girepository-1.0"}
do
  [ -n "$d" ] || continue
  [ -d "$d" ] && PREFIX_TYPELIB_DIRS+=("$d")
done
for d in \
  /usr/lib/girepository-1.0 \
  /usr/lib64/girepository-1.0 \
  "/usr/lib/${MULTIARCH_LIB}/girepository-1.0"
do
  [ -d "$d" ] && SYSTEM_TYPELIB_DIRS+=("$d")
done
TYPELIB_DIRS=("${PREFIX_TYPELIB_DIRS[@]}" "${SYSTEM_TYPELIB_DIRS[@]}")
if [ "${#TYPELIB_DIRS[@]}" -eq 0 ]; then
  echo "error: no girepository-1.0 directory on build host" >&2
  exit 1
fi

# Names are case-sensitive (cairo-1.0 is lowercase on most distros).
REQUIRED_TYPELIBS=(
  Gtk-4.0 Adw-1 Gdk-4.0 Gsk-4.0
  GLib-2.0 GObject-2.0 Gio-2.0 GModule-2.0
  GdkPixbuf-2.0 Graphene-1.0 HarfBuzz-0.0
  Pango-1.0 PangoCairo-1.0
  cairo-1.0 freetype2-2.0 fontconfig-2.0
  xlib-2.0
)
# Must match bundled libglib/libgio when using GNOME_PREFIX.
PREFIX_REQUIRED_TYPELIBS=(
  GLib-2.0 GObject-2.0 Gio-2.0 GModule-2.0
)
# Optional but useful on Wayland/X11 hosts
OPTIONAL_TYPELIBS=(
  # PyGObject ≥3.52 uses GIRepository-3.0 (libgirepository-2.0).
  # Keep 2.0 optional for older build hosts.
  GIRepository-3.0 GIRepository-2.0
  GdkWayland-4.0 GdkX11-4.0
  Soup-3.0 Soup-2.4 Json-1.0
)

copy_typelib() {
  local name="$1" required="$2"
  local search_dirs=("${TYPELIB_DIRS[@]}")
  # Force prefix-only search for GLib stack when GNOME_PREFIX is active.
  if [ -n "${GNOME_PREFIX:-}" ]; then
    local t
    for t in "${PREFIX_REQUIRED_TYPELIBS[@]}"; do
      if [ "$t" = "$name" ]; then
        search_dirs=("${PREFIX_TYPELIB_DIRS[@]}")
        break
      fi
    done
  fi
  local found="" dir
  for dir in "${search_dirs[@]}"; do
    if [ -f "${dir}/${name}.typelib" ]; then
      found="${dir}/${name}.typelib"
      break
    fi
  done
  if [ -n "$found" ]; then
    echo "    ${name}.typelib ← ${found}"
    install -D -m644 "$found" \
      "${APPDIR}/usr/lib/girepository-1.0/${name}.typelib"
    return 0
  fi
  if [ "$required" = "1" ]; then
    echo "error: missing required typelib ${name}.typelib" >&2
    if [ -n "${GNOME_PREFIX:-}" ]; then
      for t in "${PREFIX_REQUIRED_TYPELIBS[@]}"; do
        if [ "$t" = "$name" ]; then
          echo "       (must come from GNOME_PREFIX — run appimage/build-gnome-prefix.sh)" >&2
          break
        fi
      done
    fi
    return 1
  fi
  echo "    optional typelib missing: ${name}"
  return 0
}

for t in "${REQUIRED_TYPELIBS[@]}"; do
  copy_typelib "$t" 1
done
for t in "${OPTIONAL_TYPELIBS[@]}"; do
  copy_typelib "$t" 0 || true
done
# Need GIRepository-3.0 (current) or 2.0 (older hosts).
if [ ! -f "${APPDIR}/usr/lib/girepository-1.0/GIRepository-3.0.typelib" ] \
  && [ ! -f "${APPDIR}/usr/lib/girepository-1.0/GIRepository-2.0.typelib" ]; then
  echo "error: missing GIRepository-3.0.typelib (install gir1.2-girepository-3.0)" >&2
  exit 1
fi

# AppImageHub / older hosts: Gio.ApplicationFlags.DEFAULT_FLAGS needs GLib ≥2.74 typelib.
GIO_TL="${APPDIR}/usr/lib/girepository-1.0/Gio-2.0.typelib"
if [ ! -f "$GIO_TL" ] || ! grep -a -q 'DEFAULT_FLAGS' "$GIO_TL"; then
  echo "error: AppDir Gio-2.0.typelib lacks DEFAULT_FLAGS (got stale host typelib?)" >&2
  echo "       path: ${GIO_TL}" >&2
  exit 1
fi
echo "    OK: Gio-2.0.typelib contains DEFAULT_FLAGS"

# ---------------------------------------------------------------------------
# Helpers: copy shared libraries and binaries (via ldd)
# ---------------------------------------------------------------------------
# Libraries that must come from the *host* (never ship in the AppImage).
# Mixing build-host copies with a newer distro breaks NVIDIA/Wayland startup,
# host bash/Wine (readline), and host ffmpeg (libstdc++ GLIBCXX).
# Keep libepoxy (dlopens host GL). App-side OpenSSL/Python stay bundled.
is_host_provided_lib() {
  local base
  base="$(basename "$1")"
  case "$base" in
    # GPU / compositor
    libwayland-*.so*|libEGL*.so*|libGL.so*|libGLX*.so*|libGLdispatch*.so*| \
    libOpenGL.so*|libGLESv*.so*|libgbm.so*|libdrm.so*|libdrm_*.so*| \
    libglapi.so*|libnvidia*.so*|libcuda*.so*|libvulkan.so*|libVkLayer*.so*)
      return 0
      ;;
    # Shell / TTY (host bash)
    libreadline.so*|libhistory.so*|libtinfo.so*|libncurses*.so*)
      return 0
      ;;
    # glibc NSS / name services
    libresolv.so*|libnsl.so*|libnss_*.so*)
      return 0
      ;;
    # glibc's vector math library (x86_64 FFmpeg builds link it); it must
    # match the host libc/libm, never the build host's copy.
    libmvec.so*)
      return 0
      ;;
    # Session / device (portals, eject, udev)
    libsystemd.so*|libudev.so*|libdbus-1.so*)
      return 0
      ;;
    # Audio backends pulled by fat ffmpeg (use host if needed)
    libasound.so*|libpulse.so*|libpulsecommon-*.so*|libjack.so*| \
    libpipewire*.so*|libspa-*.so*)
      return 0
      ;;
    # Toolchain — host libstdc++ is backward-compatible; bundling an old one
    # breaks newer host CLIs under LD_LIBRARY_PATH.
    libstdc++.so*|libgcc_s.so*)
      return 0
      ;;
  esac
  return 1
}

copy_lib() {
  local src="$1"
  [ -f "$src" ] || return 1
  # Prefer the real file so versioned sonames land in AppDir.
  local real
  real="$(readlink -f "$src" 2>/dev/null || echo "$src")"
  [ -f "$real" ] || real="$src"
  local base
  base="$(basename "$real")"
  if is_host_provided_lib "$base"; then
    return 0
  fi
  if [ ! -e "${APPDIR}/usr/lib/${base}" ]; then
    install -D -m755 "$real" "${APPDIR}/usr/lib/${base}" 2>/dev/null || return 1
  fi
  return 0
}

# Resolve a soname via GNOME_PREFIX, ldconfig, then common lib dirs.
resolve_soname() {
  local soname="$1"
  local path="" cand
  if [ -n "${GNOME_PREFIX:-}" ]; then
    for cand in \
      "${GNOME_PREFIX}/lib/${soname}" \
      "${GNOME_PREFIX}/lib/${MULTIARCH_LIB}/${soname}"
    do
      if [ -e "$cand" ]; then
        printf '%s\n' "$cand"
        return 0
      fi
    done
  fi
  # || true: awk early-exit SIGPIPEs ldconfig under pipefail
  path="$(ldconfig -p 2>/dev/null | awk -v n="$soname" '$1==n {print $NF; exit}' || true)"
  if [ -n "$path" ] && [ -f "$path" ]; then
    printf '%s\n' "$path"
    return 0
  fi
  for cand in \
    "/usr/lib/${soname}" \
    "/usr/lib64/${soname}" \
    "/usr/lib/${MULTIARCH_LIB}/${soname}" \
    "/usr/lib/glibc-hwcaps/x86-64-v3/${soname}" \
    "/usr/lib/glibc-hwcaps/x86-64-v2/${soname}"
  do
    if [ -e "$cand" ]; then
      printf '%s\n' "$cand"
      return 0
    fi
  done
  return 1
}

# Create DT_SONAME symlinks so the dynamic linker finds versioned .so.N files.
ensure_soname_links() {
  local libdir="${APPDIR}/usr/lib"
  [ -d "$libdir" ] || return 0
  local f soname base
  # shellcheck disable=SC2044
  for f in "$libdir"/lib*.so*; do
    [ -f "$f" ] || continue
    [ -L "$f" ] && continue
    base="$(basename "$f")"
    soname="$(readelf -d "$f" 2>/dev/null | awk -F'[][]' '/SONAME/ {print $2; exit}' || true)"
    if [ -n "$soname" ] && [ "$soname" != "$base" ]; then
      if [ ! -e "${libdir}/${soname}" ]; then
        ln -sfn "$base" "${libdir}/${soname}"
      fi
    fi
    # Also link libfoo.so.N.M.P → libfoo.so.N when filename is fully versioned
    case "$base" in
      *.so.[0-9]*.[0-9]*)
        local short
        short="$(echo "$base" | sed -E 's/(\.so\.[0-9]+)\..*/\1/')"
        if [ -n "$short" ] && [ "$short" != "$base" ] && [ ! -e "${libdir}/${short}" ]; then
          ln -sfn "$base" "${libdir}/${short}"
        fi
        ;;
    esac
  done
}

bundle_ldd_deps() {
  local real
  real="$(readlink -f "$1")"
  # ldd exits non-zero for a fully static binary ("not a dynamic executable");
  # that just means there is nothing to bundle, so it must not trip pipefail.
  { ldd "$real" 2>/dev/null || true; } | awk '
    /=> \// { print $3 }
    /^\t\// { print $1 }
  ' | while read -r lib; do
    [ -n "$lib" ] || continue
    [ -f "$lib" ] || continue
    case "$lib" in
      *ld-linux*) continue ;;
      *linux-vdso*) continue ;;
      */libc.so.*) continue ;;
      */libm.so.*) continue ;;
      */libdl.so.*) continue ;;
      */librt.so.*) continue ;;
      */libpthread.so.*) continue ;;
    esac
    if is_host_provided_lib "$lib"; then
      continue
    fi
    copy_lib "$lib" || true
  done
}

# linuxdeploy / ldd may still drop host-only libs into AppDir — purge before pack.
strip_host_provided_libs() {
  local libdir="${APPDIR}/usr/lib"
  local f base removed=0
  [ -d "$libdir" ] || return 0
  # shellcheck disable=SC2044
  for f in "$libdir"/lib*.so*; do
    [ -e "$f" ] || continue
    base="$(basename "$f")"
    if is_host_provided_lib "$base"; then
      rm -f "$f"
      removed=$((removed + 1))
    fi
  done
  # DRI / GLVND vendor trees belong to the host GPU stack.
  for d in \
    "${APPDIR}/usr/lib/dri" \
    "${APPDIR}/usr/lib/glvnd" \
    "${APPDIR}/usr/share/glvnd" \
    "${APPDIR}/usr/lib/${MULTIARCH_LIB}/dri"
  do
    if [ -e "$d" ]; then
      rm -rf "$d"
      removed=$((removed + 1))
    fi
  done
  # Stale interpreter leftovers (wrong major.minor next to the bundled one).
  for f in "$libdir"/libpython3.10.so*; do
    [ -e "$f" ] || continue
    rm -f "$f"
    removed=$((removed + 1))
  done
  if [ "$removed" -gt 0 ]; then
    echo "    removed ${removed} host-provided path(s) from AppDir"
  fi
}

assert_no_host_provided_libs() {
  local libdir="${APPDIR}/usr/lib"
  local f base leftovers=0
  [ -d "$libdir" ] || return 0
  # shellcheck disable=SC2044
  for f in "$libdir"/lib*.so*; do
    [ -e "$f" ] || continue
    base="$(basename "$f")"
    if is_host_provided_lib "$base"; then
      echo "error: AppDir still contains host-provided lib: ${base}" >&2
      leftovers=1
    fi
  done
  for d in "${APPDIR}/usr/lib/dri" "${APPDIR}/usr/lib/glvnd" "${APPDIR}/usr/share/glvnd"; do
    if [ -e "$d" ]; then
      echo "error: AppDir still contains host graphics tree: ${d}" >&2
      leftovers=1
    fi
  done
  if [ "$leftovers" -ne 0 ]; then
    return 1
  fi
  echo "    OK: host GPU/shell/NSS/session/audio/libstdc++ libs not in AppDir"
}

# Bundle host Python stdlib so the AppImage does not need host Python X.Y.
bundle_python_stdlib() {
  local pyver platlib
  pyver="$("$PYTHON" -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")')"
  # Fedora/RHEL use lib64; Debian/Ubuntu use lib. Match the interpreter.
  platlib="$("$PYTHON" -c 'import sys; print(sys.platlibdir)')"
  local src=""
  # Prefer a tree that actually contains the stdlib (empty /usr/lib/pythonX.Y
  # stubs exist on some Fedora layouts while real modules live under lib64).
  for cand in \
    "/usr/${platlib}/python${pyver}" \
    "/usr/lib64/python${pyver}" \
    "/usr/lib/python${pyver}"
  do
    if [ -f "${cand}/encodings/__init__.py" ] || [ -f "${cand}/os.py" ]; then
      src="$cand"
      break
    fi
  done
  if [ -z "$src" ]; then
    echo "error: Python stdlib not found under /usr/{lib,lib64}/python${pyver}" >&2
    return 1
  fi
  local dest="${APPDIR}/usr/${platlib}/python${pyver}"
  echo "==> bundling Python ${pyver} stdlib from ${src} → usr/${platlib}/python${pyver}"
  rm -rf "$dest"
  mkdir -p "$dest"
  # Copy with exclusions to keep size reasonable (no tests / idle / bytecode).
  "$PYTHON" - "$src" "$dest" <<'PY'
import shutil
import sys
from pathlib import Path

src = Path(sys.argv[1])
dst = Path(sys.argv[2])

EXCLUDE_DIR_NAMES = {
    "__pycache__",
    "test",
    "tests",
    "idle_test",
    "idlelib",
    "turtledemo",
    "tkinter",
    "ensurepip",
    "pydoc_data",
    # NEVER ship host site-packages (PyQt6, random pip deps, …).
    # App deps (mutagen, gi) go in usr/lib/python3/site-packages instead.
    "site-packages",
    "dist-packages",
}
# config-*: contains static python.o — linuxdeploy/patchelf choke on it
EXCLUDE_DIR_PREFIXES = ("config-",)
EXCLUDE_SUFFIXES = (".pyc", ".pyo", ".o", ".a")

def ignore(directory, names):
    skipped = []
    for name in names:
        if name in EXCLUDE_DIR_NAMES:
            skipped.append(name)
            continue
        if any(name.startswith(p) for p in EXCLUDE_DIR_PREFIXES):
            skipped.append(name)
            continue
        if name.endswith(EXCLUDE_SUFFIXES):
            skipped.append(name)
            continue
        if name.endswith("-gdb.py"):
            skipped.append(name)
            continue
    return skipped

shutil.copytree(src, dst, dirs_exist_ok=True, ignore=ignore, symlinks=True)
# Empty site-packages so "import site" paths exist but stay clean.
(dst / "site-packages").mkdir(parents=True, exist_ok=True)
print(f"    python stdlib → {dst} (host site-packages excluded)")
PY
  # Mirror under the other lib dir so either PYTHONHOME layout resolves.
  if [ "$platlib" = "lib64" ]; then
    mkdir -p "${APPDIR}/usr/lib"
    ln -sfn "../lib64/python${pyver}" "${APPDIR}/usr/lib/python${pyver}"
  else
    mkdir -p "${APPDIR}/usr/lib64"
    ln -sfn "../lib/python${pyver}" "${APPDIR}/usr/lib64/python${pyver}"
  fi
  # Ensure lib-dynload extension modules' deps are bundled
  if [ -d "${dest}/lib-dynload" ]; then
    find "${dest}/lib-dynload" -name '*.so' 2>/dev/null | while read -r so; do
      bundle_ldd_deps "$so" || true
    done
  fi
}

copy_bin_with_libs() {
  local src="$1"
  local dest_name="${2:-$(basename "$src")}"
  if [ ! -x "$src" ]; then
    return 1
  fi
  echo "    bundling $src → usr/bin/${dest_name}"
  install -D -m755 "$src" "${APPDIR}/usr/bin/${dest_name}"
  bundle_ldd_deps "$src"
  return 0
}

echo "==> bundling helper binaries + libraries"
# Shared libs used by gi._gi*.so (must run after bundle_ldd_deps is defined)
find "${APPDIR}/usr/lib/python3/site-packages/gi" -name '*.so' 2>/dev/null | while read -r so; do
  bundle_ldd_deps "$so" || true
done

ensure_soname_links

# ---------------------------------------------------------------------------
# CA certificates for bundled OpenSSL / Python ssl
# Ubuntu OpenSSL looks for /usr/lib/ssl/cert.pem — ship the host CA bundle there.
# ---------------------------------------------------------------------------
echo "==> bundling CA certificates for TLS"
mkdir -p "${APPDIR}/usr/lib/ssl/certs"
CA_SRC=""
for cand in \
  /etc/ssl/certs/ca-certificates.crt \
  /etc/pki/tls/certs/ca-bundle.crt \
  /etc/pki/tls/cert.pem
do
  if [ -f "$cand" ]; then
    CA_SRC="$cand"
    break
  fi
done
if [ -z "$CA_SRC" ]; then
  echo "error: no CA certificate bundle on build host (install ca-certificates)" >&2
  exit 1
fi
install -D -m644 "$CA_SRC" "${APPDIR}/usr/lib/ssl/cert.pem"
# Also expose under OPENSSLDIR-style paths used by some builds.
ln -sfn cert.pem "${APPDIR}/usr/lib/ssl/cert.pem.bundle" 2>/dev/null || true
echo "    CA bundle from $CA_SRC → usr/lib/ssl/cert.pem"

HOST_PYTHON="$(readlink -f "$(command -v "$PYTHON")")"
PY_VER="$("$PYTHON" -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")')"
copy_bin_with_libs "$HOST_PYTHON" "python3" || true
copy_bin_with_libs "$HOST_PYTHON" "python${PY_VER}" || true
# Keep versioned interpreter name (gi modules are ABI-tagged).
if [ -x "/usr/bin/python${PY_VER}" ]; then
  copy_bin_with_libs "/usr/bin/python${PY_VER}" "python${PY_VER}" || true
fi
# Symlink python3 → versioned if needed
if [ ! -e "${APPDIR}/usr/bin/python3" ] && [ -x "${APPDIR}/usr/bin/python${PY_VER}" ]; then
  ln -sfn "python${PY_VER}" "${APPDIR}/usr/bin/python3"
fi

# libpython is critical (Debian multiarch + Fedora lib64 + deadsnakes)
for lib in \
  /usr/lib/libpython3*.so* \
  /usr/lib64/libpython3*.so* \
  "/usr/lib/${MULTIARCH_LIB}"/libpython3*.so*
do
  [ -f "$lib" ] || continue
  copy_lib "$lib" || true
done

# Full stdlib — without this the AppImage only runs on hosts with the same Python.
bundle_python_stdlib

# Optical / encode tools — libcdio-paranoia only (not classic Xiph cdparanoia).
if command -v cd-paranoia >/dev/null 2>&1; then
  copy_bin_with_libs "$(command -v cd-paranoia)" cd-paranoia
  ln -sfn cd-paranoia "${APPDIR}/usr/bin/cdparanoia"
else
  echo "error: cd-paranoia (libcdio-paranoia) required on build host for a working AppImage" >&2
  exit 1
fi

# ffmpeg encodes every output format (libmp3lame, libopus, libvorbis, flac,
# wavpack, alac, aac), so the build host must have it with those encoders. CI
# puts the pinned FFmpeg 9.1 build (appimage/fetch-ffmpeg.sh) first on PATH;
# it links its codec libraries statically, so only glibc is left to resolve.
if command -v ffmpeg >/dev/null 2>&1; then
  ffmpeg_bin="$(readlink -f "$(command -v ffmpeg)")"
  echo "    $("$ffmpeg_bin" -version | head -1)"
  copy_bin_with_libs "$ffmpeg_bin" ffmpeg
  # Ship the license text that comes with a prebuilt tarball (<root>/bin/ffmpeg
  # next to <root>/LICENSE.txt).
  ffmpeg_license="$(dirname "$(dirname "$ffmpeg_bin")")/LICENSE.txt"
  if [ -f "$ffmpeg_license" ]; then
    install -D -m644 "$ffmpeg_license" "${APPDIR}/usr/share/licenses/ffmpeg/LICENSE.txt"
  fi
  host_encoders="$(ffmpeg -hide_banner -encoders 2>/dev/null || true)"
  for enc in libmp3lame libopus libvorbis flac wavpack alac; do
    if ! grep -Eq "^ A[.A-Z]{5} ${enc} " <<<"$host_encoders"; then
      echo "error: host ffmpeg has no ${enc} encoder (needed for a working AppImage)" >&2
      exit 1
    fi
  done
else
  echo "error: ffmpeg required on build host for a working AppImage" >&2
  exit 1
fi

if command -v eject >/dev/null 2>&1; then
  copy_bin_with_libs "$(command -v eject)" eject || true
else
  echo "    warning: eject not on host (optional)"
fi

# libdiscid optional (MusicBrainz discid put path)
for lib in /usr/lib/libdiscid.so* /usr/lib64/libdiscid.so* \
  "/usr/lib/${MULTIARCH_LIB}"/libdiscid.so*; do
  [ -f "$lib" ] || continue
  install -D -m755 "$lib" "${APPDIR}/usr/lib/$(basename "$lib")" 2>/dev/null || true
done

# GTK / Adwaita / related shared objects
echo "==> bundling GTK 4 / libadwaita libraries"
# Note: graphene SONAME is libgraphene-1.0.so.0 (not .so.1).
for soname in libgtk-4.so.1 libadwaita-1.so.0 libgdk_pixbuf-2.0.so.0 \
  libpango-1.0.so.0 libpangocairo-1.0.so.0 libgobject-2.0.so.0 \
  libglib-2.0.so.0 libgio-2.0.so.0 libgmodule-2.0.so.0 \
  libgraphene-1.0.so.0 libharfbuzz.so.0 libepoxy.so.0 \
  libcairo.so.2 libfribidi.so.0 libcloudproviders.so.0 \
  libgirepository-2.0.so.0 libgirepository-1.0.so.1 \
  libffi.so.8 libpcre2-8.so.0; do
  path="$(resolve_soname "$soname" || true)"
  if [ -n "$path" ] && [ -f "$path" ]; then
    echo "    lib $path"
    copy_lib "$path"
    bundle_ldd_deps "$path"
  else
    echo "    warning: $soname not found on host"
  fi
done

# GdkPixbuf loaders (PNG/JPEG often built-in; ship any host plugins + cache).
# Ubuntu 24.04+: SVG lives in librsvg2-common — without it, AppImage icons blank.
# Ubuntu 26.04 renamed libpixbufloader-svg.so → libpixbufloader_svg.so.
echo "==> bundling gdk-pixbuf loaders"
# Prefer multiarch (Debian/Ubuntu); fall back to legacy /usr/lib paths.
for pbdir in \
  "/usr/lib/${MULTIARCH_LIB}/gdk-pixbuf-2.0" \
  /usr/lib64/gdk-pixbuf-2.0 \
  /usr/lib/gdk-pixbuf-2.0
do
  if [ -d "$pbdir" ]; then
    mkdir -p "${APPDIR}/usr/lib"
    cp -a "$pbdir" "${APPDIR}/usr/lib/" 2>/dev/null || true
    find "${APPDIR}/usr/lib/gdk-pixbuf-2.0" -name '*.so' 2>/dev/null | while read -r so; do
      bundle_ldd_deps "$so" || true
    done
    break
  fi
done
find_svg_loader() {
  # Hyphen (≤24.04) or underscore (26.04+).
  find "${1:-.}" \( -name 'libpixbufloader-svg.so' -o -name 'libpixbufloader_svg.so' \) 2>/dev/null | head -1
}
# Ensure SVG loader is present (host package may put it only under multiarch).
if [ -z "$(find_svg_loader "${APPDIR}/usr/lib/gdk-pixbuf-2.0")" ]; then
  for cand in \
    "/usr/lib/${MULTIARCH_LIB}/gdk-pixbuf-2.0"/*/loaders/libpixbufloader_svg.so \
    "/usr/lib/${MULTIARCH_LIB}/gdk-pixbuf-2.0"/*/loaders/libpixbufloader-svg.so \
    /usr/lib64/gdk-pixbuf-2.0/*/loaders/libpixbufloader_svg.so \
    /usr/lib64/gdk-pixbuf-2.0/*/loaders/libpixbufloader-svg.so \
    /usr/lib/gdk-pixbuf-2.0/*/loaders/libpixbufloader_svg.so \
    /usr/lib/gdk-pixbuf-2.0/*/loaders/libpixbufloader-svg.so
  do
    [ -f "$cand" ] || continue
    dest_dir="${APPDIR}/usr/lib/gdk-pixbuf-2.0/2.10.0/loaders"
    mkdir -p "$dest_dir"
    install -D -m755 "$cand" "${dest_dir}/$(basename "$cand")"
    bundle_ldd_deps "$cand" || true
    # librsvg itself (loader dlopens it)
    for soname in librsvg-2.so.2; do
      path="$(resolve_soname "$soname" || true)"
      if [ -n "$path" ] && [ -f "$path" ]; then
        copy_lib "$path"
        bundle_ldd_deps "$path" || true
      fi
    done
    echo "    installed SVG loader from ${cand}"
    break
  done
fi
if command -v gdk-pixbuf-query-loaders >/dev/null 2>&1; then
  for loaders_dir in "${APPDIR}/usr/lib"/gdk-pixbuf-2.0/*/loaders; do
    [ -d "$loaders_dir" ] || continue
    cache="${loaders_dir}/../loaders.cache"
    # Query with AppDir path so the cache matches the packaged tree.
    GDK_PIXBUF_MODULEDIR="$loaders_dir" \
      gdk-pixbuf-query-loaders >"$cache" 2>/dev/null || true
    # Rewrite absolute host paths to $APPDIR-relative placeholders AppRun can use
    # (cache stores absolute paths; AppRun sets GDK_PIXBUF_MODULE_FILE when present).
    if [ -f "$cache" ]; then
      sed -i "s|$APPDIR|./|g" "$cache" 2>/dev/null || true
    fi
  done
fi
# Hard-fail: symbolic / scalable icons are SVG — missing loader → blank UI icons.
SVG_LOADER="$(find_svg_loader "${APPDIR}/usr/lib/gdk-pixbuf-2.0")"
if [ -z "$SVG_LOADER" ]; then
  echo "error: SVG pixbuf loader missing from AppDir (libpixbufloader[_-]svg.so)" >&2
  echo "       install librsvg2-common (Debian/Ubuntu) or equivalent, then rebuild" >&2
  exit 1
fi
SVG_CACHE_OK=0
for cache in "${APPDIR}/usr/lib"/gdk-pixbuf-2.0/*/loaders.cache; do
  [ -f "$cache" ] || continue
  if grep -E -q 'libpixbufloader[_-]svg' "$cache" 2>/dev/null; then
    SVG_CACHE_OK=1
    break
  fi
done
if [ "$SVG_CACHE_OK" -ne 1 ]; then
  echo "error: loaders.cache has no SVG entry (gdk-pixbuf-query-loaders failed?)" >&2
  exit 1
fi
echo "    OK: SVG pixbuf loader + cache entry present (${SVG_LOADER##*/})"

# Never leave shared objects in usr/bin
find "${APPDIR}/usr/bin" -name 'lib*.so*' -delete 2>/dev/null || true

echo "==> ensuring library soname symlinks"
ensure_soname_links

# AccurateRip offset helper
AR_SRC="${ROOT}/src/ready2rip/native/ar_offset_scan.c"
if [ -f "$AR_SRC" ]; then
  echo "==> building ar_offset_scan"
  gcc -O3 -o "${APPDIR}/usr/bin/ar_offset_scan" "$AR_SRC"
fi

# ---------------------------------------------------------------------------
# Desktop entry + icon
# ---------------------------------------------------------------------------
echo "==> desktop entry and icon"
# The checked-in desktop file carries no version: X-AppImage-Version is stamped
# here from meson.build's version (VERSION above), the single source of truth.
install_desktop() {
  install -D -m644 "${ROOT}/appimage/io.github.gnostiko.ready2rip.desktop" "$1"
  sed -i 's/^Exec=.*/Exec=ready2rip/' "$1"
  sed -i '/^X-AppImage-Version=/d' "$1"
  printf 'X-AppImage-Version=%s\n' "$VERSION" >> "$1"
}
install_desktop "${APPDIR}/${APP_ID}.desktop"
install_desktop "${APPDIR}/usr/share/applications/${APP_ID}.desktop"

install_app_icons

if command -v glib-compile-schemas >/dev/null 2>&1; then
  echo "==> glib-compile-schemas"
  glib-compile-schemas "${APPDIR}/usr/share/glib-2.0/schemas"
else
  echo "error: glib-compile-schemas required" >&2
  exit 1
fi

install -D -m755 "${ROOT}/appimage/AppRun.in" "${APPDIR}/AppRun"

# Ensure ready2rip launcher exists (Meson should install it)
if [ ! -x "${APPDIR}/usr/bin/ready2rip" ]; then
  cat > "${APPDIR}/usr/bin/ready2rip" <<'EOF'
#!/bin/sh
DIR="$(cd "$(dirname "$(readlink -f "$0")")/../.." && pwd)"
exec "${DIR}/AppRun" "$@"
EOF
  chmod +x "${APPDIR}/usr/bin/ready2rip"
fi

# ---------------------------------------------------------------------------
# linuxdeploy for remaining deps + gtk plugin (best effort)
# ---------------------------------------------------------------------------
echo "==> linuxdeploy"
# Plugin must be on PATH as linuxdeploy-plugin-gtk (name without .sh is ok if linked).
export PATH="${TOOLS}:${PATH}"
if [ ! -e "${TOOLS}/linuxdeploy-plugin-gtk" ]; then
  ln -sfn linuxdeploy-plugin-gtk.sh "${TOOLS}/linuxdeploy-plugin-gtk"
fi
# Newer glibc RELR sections make linuxdeploy's bundled strip fail noisily.
export NO_STRIP=1
# ready2rip uses GTK via PyGObject — executables are not linked to libgtk, so
# the plugin cannot auto-detect. Force GTK 4.
export DEPLOY_GTK_VERSION=4

# Drop static objects that confuse patchelf (wrong ELF type).
find "${APPDIR}" \( -name '*.o' -o -name '*.a' \) -type f -delete 2>/dev/null || true

# Safety: never let host Python site-packages (PyQt6, etc.) into linuxdeploy.
# Those trees pull Qt and hundreds of unrelated libraries.
for junk in \
  "${APPDIR}/usr/lib"/python3.*/site-packages \
  "${APPDIR}/usr/lib64"/python3.*/site-packages
do
  [ -e "$junk" ] || continue
  # Keep the directory, wipe contents (stdlib path may expect it).
  find "$junk" -mindepth 1 -maxdepth 1 -exec rm -rf {} + 2>/dev/null || true
done

# Verbosity: 0=debug 1=info (default, very chatty) 2=warning 3=error.
# Full log kept for debugging; terminal only shows a short summary.
LD_LOG="${ROOT}/build-appimage/linuxdeploy.log"
mkdir -p "$(dirname "$LD_LOG")"

# GTK plugin needs pkg-config metadata (gtk4.pc). Without -devel packages it
# fails; we already bundle GTK/typelibs manually, so the plugin is optional.
USE_GTK_PLUGIN=0
if command -v pkg-config >/dev/null 2>&1 && pkg-config --exists gtk4 2>/dev/null; then
  USE_GTK_PLUGIN=1
else
  echo "    note: gtk4.pc not found — skipping linuxdeploy GTK plugin"
  echo "          (optional: install libgtk-4-devel / gobject-introspection-devel)"
  echo "          manual GTK/typelib bundles are already in the AppDir"
fi

run_linuxdeploy() {
  # $1 = "with-gtk" or "plain"
  local mode="$1"
  local -a args=(
    --verbosity=2
    --appdir="$APPDIR"
    --executable="${APPDIR}/usr/bin/python3"
    --executable="${APPDIR}/usr/bin/cd-paranoia"
    --desktop-file="${APPDIR}/usr/share/applications/${APP_ID}.desktop"
    --icon-file="${APPDIR}/${APP_ID}.png"
  )
  if [ "$mode" = "with-gtk" ]; then
    args+=(--plugin gtk)
  fi
  "${TOOLS}/linuxdeploy" "${args[@]}"
}

set +e
: >"$LD_LOG"
if [ "$USE_GTK_PLUGIN" -eq 1 ]; then
  run_linuxdeploy with-gtk >>"$LD_LOG" 2>&1
  LD_RC=$?
  if [ "$LD_RC" -ne 0 ]; then
    echo "    warning: GTK plugin failed — retrying without it (see ${LD_LOG})" >&2
    {
      echo "----- retry without gtk plugin -----"
      run_linuxdeploy plain
    } >>"$LD_LOG" 2>&1
    LD_RC=$?
  fi
else
  run_linuxdeploy plain >>"$LD_LOG" 2>&1
  LD_RC=$?
fi
set -e
if [ "$LD_RC" -ne 0 ]; then
  echo "warning: linuxdeploy failed; continuing with manual bundles (see ${LD_LOG})" >&2
  # Show last few errors so the failure is not completely silent.
  grep -E 'ERROR:|error:' "$LD_LOG" 2>/dev/null | tail -5 >&2 || true
else
  echo "    linuxdeploy OK (details: ${LD_LOG})"
fi

# linuxdeploy may overwrite AppRun / desktop and add more libs without SONAME links
install -D -m755 "${ROOT}/appimage/AppRun.in" "${APPDIR}/AppRun"
install_desktop "${APPDIR}/${APP_ID}.desktop"
install_app_icons
# Re-assert Gio typelib after linuxdeploy (must not regress to host jammy typelib).
GIO_TL="${APPDIR}/usr/lib/girepository-1.0/Gio-2.0.typelib"
if [ -n "${GNOME_PREFIX:-}" ]; then
  for t in "${PREFIX_REQUIRED_TYPELIBS[@]}"; do
    copy_typelib "$t" 1
  done
fi
if [ ! -f "$GIO_TL" ] || ! grep -a -q 'DEFAULT_FLAGS' "$GIO_TL"; then
  echo "error: after linuxdeploy, Gio-2.0.typelib lacks DEFAULT_FLAGS" >&2
  exit 1
fi

# linuxdeploy often re-copies Wayland/EGL/GL, readline, libstdc++, etc.
echo "==> stripping host-provided libs from AppDir"
strip_host_provided_libs
ensure_soname_links
assert_no_host_provided_libs

# ---------------------------------------------------------------------------
# Smoke-test inside AppDir (isolated from host Python stdlib)
# ---------------------------------------------------------------------------
echo "==> smoke-test AppDir imports (isolated)"
set +e
(
  # Minimal env — proves we do not depend on host python modules.
  PY="${APPDIR}/usr/bin/python3"
  [ -x "$PY" ] || {
    echo "error: bundled python3 missing" >&2
    exit 1
  }
  env -i \
    HOME="${HOME:-/tmp}" \
    PATH="${APPDIR}/usr/bin:/usr/bin:/bin" \
    APPDIR="$APPDIR" \
    PYTHONHOME="${APPDIR}/usr" \
    PYTHONNOUSERSITE=1 \
    PYTHONPATH="${APPDIR}/usr/share/ready2rip:${APPDIR}/usr/lib/python3/site-packages" \
    LD_LIBRARY_PATH="${APPDIR}/usr/lib" \
    GI_TYPELIB_PATH="${APPDIR}/usr/lib/girepository-1.0" \
    GSETTINGS_SCHEMA_DIR="${APPDIR}/usr/share/glib-2.0/schemas" \
    GDK_PIXBUF_MODULE_FILE="$(echo "${APPDIR}/usr/lib"/gdk-pixbuf-2.0/*/loaders.cache 2>/dev/null | awk '{print $1; exit}')" \
    "$PY" -B - <<'PY'
import sys
from pathlib import Path

print("python", sys.version.split()[0], file=sys.stderr)
print("prefix", sys.prefix, file=sys.stderr)

# Stdlib must come from the AppDir, not the host (lib vs lib64).
stdlib = (
    Path(sys.prefix)
    / sys.platlibdir
    / f"python{sys.version_info.major}.{sys.version_info.minor}"
)
assert "build-appimage" in str(stdlib.resolve()) or "AppDir" in str(stdlib), (
    f"stdlib not from AppDir: {stdlib} (prefix={sys.prefix})"
)
assert stdlib.is_dir(), f"bundled stdlib missing: {stdlib}"
assert (stdlib / "encodings").is_dir(), f"encodings missing under {stdlib}"

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Gtk, Adw, GLib  # noqa: F401
import mutagen  # noqa: F401
import ready2rip.main  # noqa: F401
from ready2rip.util import find_cdparanoia

cp = find_cdparanoia()
assert cp, "cd-paranoia (libcdio-paranoia) not found on PATH inside AppDir"
# Prefer bundled binary
assert "AppDir" in cp or "build-appimage" in cp or cp.startswith("/tmp"), cp
print("ok: Gtk/Adw/mutagen/ready2rip/cd-paranoia", cp, file=sys.stderr)
print("ok: stdlib", stdlib, file=sys.stderr)

# TLS: bundled OpenSSL must find a CA bundle (usr/lib/ssl/cert.pem).
ca = Path(sys.prefix) / "lib" / "ssl" / "cert.pem"
assert ca.is_file() and ca.stat().st_size > 1000, f"CA bundle missing/empty: {ca}"
import os
os.environ.setdefault("SSL_CERT_FILE", str(ca))
import ssl
import urllib.request
ctx = ssl.create_default_context()
# Any HTTP response proves the TLS handshake + certificate verification worked;
# the endpoint's own status (MusicBrainz now redirects /ws/2/ to a doc page that
# can return 5xx) is not what this check is about.
import urllib.error
try:
    with urllib.request.urlopen(
        "https://musicbrainz.org/ws/2/", timeout=20, context=ctx
    ) as resp:
        status = resp.status
except urllib.error.HTTPError as exc:
    status = exc.code
print("ok: TLS CA + MusicBrainz HTTPS (HTTP %s)" % status, ca, file=sys.stderr)
PY
)
SMOKE=$?
set -e
if [ "$SMOKE" -ne 0 ]; then
  echo "error: AppDir smoke-test failed — fix packaging before release" >&2
  exit 1
fi

# Report glibc floor so we know which distros can run this image.
if command -v objdump >/dev/null 2>&1; then
  echo "==> glibc symbol floor (build host libraries)"
  MAX_GLIBC="2.0"
  for f in \
    "${APPDIR}/usr/bin/python3" \
    "${APPDIR}/usr/lib"/libpython3*.so* \
    "${APPDIR}/usr/lib/libgtk-4.so.1" \
    "${APPDIR}/usr/lib/libglib-2.0.so.0" \
    "${APPDIR}/usr/lib/libadwaita-1.so.0"
  do
    [ -e "$f" ] || continue
    ver="$(objdump -T "$f" 2>/dev/null | grep -oE 'GLIBC_[0-9.]+' | sort -uV | tail -1 | sed 's/GLIBC_//')"
    if [ -n "$ver" ]; then
      echo "    $(basename "$f"): GLIBC_${ver}"
      if printf '%s\n' "$MAX_GLIBC" "$ver" | sort -V | tail -1 | grep -qx "$ver"; then
        MAX_GLIBC="$ver"
      fi
    fi
  done
  echo "    → this AppImage needs host glibc >= ${MAX_GLIBC}"
  echo "    (CI builds on Ubuntu 26.04 / glibc 2.43; use deb/rpm on older hosts)"
fi

# ---------------------------------------------------------------------------
# Pack (embed GitHub update info for Gear Lever / AppImageUpdate)
# ---------------------------------------------------------------------------
echo "==> appimagetool (update info for Gear Lever)"
rm -f "${DIST}/${OUT_NAME}" "${DIST}/${OUT_NAME}.zsync"
install -D -m755 "${ROOT}/appimage/AppRun.in" "${APPDIR}/AppRun"
# Full hicolor + root PNG again so appimagetool embeds .DirIcon correctly.
install_app_icons
# Avoid shipping extract leftovers
rm -rf "${ROOT}/squashfs-root" 2>/dev/null || true

if ! command -v zsyncmake >/dev/null 2>&1; then
  echo "    note: zsyncmake not on PATH — embedding update info only;"
  echo "          install zsync (zsyncmake) to also emit .AppImage.zsync for delta updates"
fi

# -u embeds .upd_info (read by Gear Lever + AppImageUpdate) and, when
# zsyncmake is available, writes a sibling .zsync next to the AppImage.
# Optional GPG signing: SIGN=1, SIGN_KEY=<fpr>, APPIMAGETOOL_SIGN_PASSPHRASE.
SIGN_ARGS=()
if [ "${SIGN:-0}" = "1" ]; then
  need gpg
  SIGN_ARGS+=(--sign)
  if [ -n "${SIGN_KEY:-}" ]; then
    SIGN_ARGS+=(--sign-key "$SIGN_KEY")
  fi
  echo "    signing with GPG key ${SIGN_KEY:-default}"
fi

set +e
ARCH="$ARCH" "${TOOLS}/appimagetool" \
  --no-appstream \
  -u "${UPDATE_INFORMATION}" \
  "${SIGN_ARGS[@]}" \
  "$APPDIR" \
  "${DIST}/${OUT_NAME}"
AT_RC=$?
if [ "$AT_RC" -ne 0 ]; then
  echo "warning: appimagetool with -u failed; retrying without update info" >&2
  ARCH="$ARCH" "${TOOLS}/appimagetool" --no-appstream \
    "${SIGN_ARGS[@]}" \
    "$APPDIR" "${DIST}/${OUT_NAME}"
  AT_RC=$?
fi
set -e
if [ "$AT_RC" -ne 0 ]; then
  echo "error: appimagetool failed" >&2
  exit 1
fi

if [ "${SIGN:-0}" = "1" ]; then
  echo "    GPG signing requested (APPIMAGETOOL_FORCE_SIGN=${APPIMAGETOOL_FORCE_SIGN:-0})"
fi

chmod +x "${DIST}/${OUT_NAME}"

# appimagetool may write the .zsync next to the AppImage or in CWD
if [ -f "${DIST}/${OUT_NAME}.zsync" ]; then
  :
elif [ -f "${OUT_NAME}.zsync" ]; then
  mv -f "${OUT_NAME}.zsync" "${DIST}/${OUT_NAME}.zsync"
elif [ -f "${ROOT}/${OUT_NAME}.zsync" ]; then
  mv -f "${ROOT}/${OUT_NAME}.zsync" "${DIST}/${OUT_NAME}.zsync"
fi

# Verify embedded update information (what Gear Lever reads via readelf)
if command -v readelf >/dev/null 2>&1; then
  EMBEDDED="$(readelf --string-dump=.upd_info --wide "${DIST}/${OUT_NAME}" 2>/dev/null | tr '\n' ' ' || true)"
  if echo "$EMBEDDED" | grep -q 'gh-releases-zsync'; then
    echo "    embedded .upd_info OK (Gear Lever can auto-detect GitHub updates)"
  else
    echo "    warning: .upd_info not found — Gear Lever needs a manual update URL"
  fi
fi

echo
echo "Built: ${DIST}/${OUT_NAME}"
ls -lh "${DIST}/${OUT_NAME}"
if [ -f "${DIST}/${OUT_NAME}.zsync" ]; then
  ls -lh "${DIST}/${OUT_NAME}.zsync"
  echo
  echo "GitHub Release assets (upload BOTH):"
  echo "  ${DIST}/${OUT_NAME}"
  echo "  ${DIST}/${OUT_NAME}.zsync"
else
  echo
  echo "GitHub Release asset:"
  echo "  ${DIST}/${OUT_NAME}"
  echo "  (no .zsync — install zsyncmake and rebuild for delta updates)"
fi
echo
echo "Gear Lever:"
echo "  Auto: open the AppImage in Gear Lever — update URL is embedded."
echo "  Manual: Github → ${GH_OWNER}/${GH_NAME} → ${APP_NAME}-*-${ARCH}.AppImage"
echo
echo "Run:"
echo "  ${DIST}/${OUT_NAME}"
echo
echo "Users need: executable bit (chmod +x). Prefer FUSE/libfuse2 for fast launch."
echo "Do not set APPIMAGE_EXTRACT_AND_RUN=1 for normal use (slow full extract)."
