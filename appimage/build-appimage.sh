#!/usr/bin/env bash
# SPDX-FileCopyrightText: ResonChat contributors
# SPDX-License-Identifier: GPL-3.0-only
#
# Build a GTK4 / PyGObject AppImage for Gajim (PQ OMEMO2).
# Designed for Ubuntu 24.04+ builders (GitHub Actions ubuntu-24.04).
#
# Usage (repo root):
#   ./appimage/build-appimage.sh [version]
#
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

VERSION="${1:-}"
if [[ -z "$VERSION" ]]; then
  VERSION="$(git describe --tags --always 2>/dev/null | sed 's/^v//' || echo 0.0.0)"
fi
VERSION="${VERSION#v}"
ARCH="$(uname -m)"
case "$ARCH" in
  x86_64|amd64) ARCH=x86_64 ;;
  aarch64|arm64) ARCH=aarch64 ;;
esac

APPDIR="$ROOT/appimage/AppDir"
TOOLS="$ROOT/appimage/_tools"
OUT="$ROOT/appimage/Gajim-${VERSION}-${ARCH}.AppImage"

export PATH="${HOME}/.cargo/bin:${PATH}"
export PIP_BREAK_SYSTEM_PACKAGES=1
PYTHON="${PYTHON:-python3}"
PY_VER="$("$PYTHON" -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")')"

echo "==> AppImage Gajim ${VERSION} (${ARCH})"

sudo apt-get update
sudo apt-get install -y --no-install-recommends \
  build-essential curl wget unzip file \
  gettext \
  python3-pip python3-venv python3-dev python3-gi python3-gi-cairo python3-cairo \
  gir1.2-gtk-4.0 gir1.2-gtksource-5 gir1.2-adw-1 gir1.2-soup-3.0 \
  gir1.2-gstreamer-1.0 gir1.2-gst-plugins-base-1.0 gir1.2-pango-1.0 \
  libgtk-4-1 libadwaita-1-0 libgtksourceview-5-0 \
  gstreamer1.0-plugins-good gstreamer1.0-libav \
  protobuf-compiler \
  libfuse2 \
  librsvg2-bin

if ! command -v rustc >/dev/null 2>&1; then
  curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh -s -- -y
  # shellcheck disable=SC1091
  source "${HOME}/.cargo/env"
fi

"$ROOT/scripts/ci_install_pq.sh"
"$PYTHON" -m pip install --upgrade pip wheel
"$PYTHON" ./make.py build
# omemo-pq is not on PyPI; deps already provided by ci_install_pq.sh
"$PYTHON" -m pip install --upgrade --no-deps .

mkdir -p "$TOOLS"
linuxdeploy_bin="$TOOLS/linuxdeploy-${ARCH}.AppImage"
gtk_plugin="$TOOLS/linuxdeploy-plugin-gtk.sh"
appimagetool_bin="$TOOLS/appimagetool-${ARCH}.AppImage"

if [[ ! -x "$linuxdeploy_bin" ]]; then
  wget -q -O "$linuxdeploy_bin" \
    "https://github.com/linuxdeploy/linuxdeploy/releases/download/continuous/linuxdeploy-${ARCH}.AppImage"
  chmod +x "$linuxdeploy_bin"
fi
if [[ ! -f "$gtk_plugin" ]]; then
  wget -q -O "$gtk_plugin" \
    "https://raw.githubusercontent.com/linuxdeploy/linuxdeploy-plugin-gtk/master/linuxdeploy-plugin-gtk.sh"
  chmod +x "$gtk_plugin"
fi
if [[ ! -x "$appimagetool_bin" ]]; then
  wget -q -O "$appimagetool_bin" \
    "https://github.com/AppImage/appimagetool/releases/download/continuous/appimagetool-${ARCH}.AppImage"
  chmod +x "$appimagetool_bin"
fi

rm -rf "$APPDIR"
mkdir -p \
  "$APPDIR/usr/bin" \
  "$APPDIR/usr/lib/python${PY_VER}/site-packages" \
  "$APPDIR/usr/share/applications" \
  "$APPDIR/usr/share/icons/hicolor/scalable/apps" \
  "$APPDIR/usr/lib/girepository-1.0"

# Bundle site-packages: gajim, nbxmpp, omemo_pq, omemo_dr, and pure-python deps
SITE_DEST="$APPDIR/usr/lib/python${PY_VER}/site-packages"
WHEEL_DIR="$ROOT/appimage/_wheels"
rm -rf "$WHEEL_DIR" && mkdir -p "$WHEEL_DIR"
(
  cd "$ROOT/vendor/pq-omemo-2/python"
  env -u CONDA_PREFIX maturin build --release -o "$WHEEL_DIR"
)
# --target cannot see system python3-gi / python3-cairo, so do not let pip
# try to build pycairo/PyGObject from sdist. Bundle pure-python deps + gajim,
# then force vendor PQ stack; copy_mod below brings in system GI/cairo.
"$PYTHON" -m pip install --upgrade --target="$SITE_DEST" \
  --find-links="$WHEEL_DIR" \
  'cryptography>=43.0.0' css-parser 'emoji>=2.6.0' 'httpx2[http2,socks]' keyring \
  'omemo-dr>=1.2.0,<2.0.0' packaging 'pillow>=9.1.0' 'precis-i18n>=1.0.0' \
  'pysequoia>=0.1.33' 'qrcode>=7.3.1' 'SQLAlchemy>=2.0.0' truststore
"$PYTHON" -m pip install --upgrade --target="$SITE_DEST" \
  --find-links="$WHEEL_DIR" --no-deps \
  "$ROOT"
"$PYTHON" -m pip install --upgrade --target="$SITE_DEST" --force-reinstall --no-deps \
  "$ROOT/vendor/python-nbxmpp" \
  "$WHEEL_DIR"/omemo_pq-*.whl

# Copy PyGObject / cairo from system
copy_mod() {
  local mod="$1"
  local src
  src="$("$PYTHON" -c "import ${mod}, os; print(os.path.dirname(${mod}.__file__))" 2>/dev/null || true)"
  if [[ -n "$src" && -d "$src" ]]; then
    cp -a "$src" "$SITE_DEST/"
  fi
}
copy_mod gi
copy_mod cairo
# _gi extension
GI_SO="$("$PYTHON" -c 'import gi._gi as m; print(m.__file__)' 2>/dev/null || true)"
if [[ -n "$GI_SO" && -f "$GI_SO" ]]; then
  cp -a "$GI_SO" "$SITE_DEST/"
fi

# Typelibs commonly needed for GTK4 / Adw / GtkSource / GStreamer
TYPELIB_SRC="/usr/lib/${ARCH}-linux-gnu/girepository-1.0"
TYPELIB_DEST="$APPDIR/usr/lib/girepository-1.0"
if [[ -d "$TYPELIB_SRC" ]]; then
  for t in \
    Gtk-4.0 Adw-1 GtkSource-5 GLib-2.0 GObject-2.0 Gio-2.0 GModule-2.0 \
    Gdk-4.0 GdkPixbuf-2.0 Gsk-4.0 Graphene-1.0 Pango-1.0 PangoCairo-1.0 \
    HarfBuzz-0.0 cairo-1.0 freetype2-2.0 GdkWayland-4.0 GdkX11-4.0 \
    Gst-1.0 GstBase-1.0 GstAudio-1.0 GstVideo-1.0 Soup-3.0 Secret-1 \
    Spelling-1
  do
    [[ -f "${TYPELIB_SRC}/${t}.typelib" ]] && cp -a "${TYPELIB_SRC}/${t}.typelib" "$TYPELIB_DEST/" || true
  done
fi

# Desktop entry + icon
if [[ -f dist/metadata/org.gajim.Gajim.desktop ]]; then
  cp dist/metadata/org.gajim.Gajim.desktop "$APPDIR/usr/share/applications/"
  # AppImage expects Exec=gajim without absolute path
  sed -i 's|^Exec=.*|Exec=gajim|' "$APPDIR/usr/share/applications/org.gajim.Gajim.desktop"
else
  cat > "$APPDIR/usr/share/applications/org.gajim.Gajim.desktop" <<EOF
[Desktop Entry]
Name=Gajim
Exec=gajim
Icon=org.gajim.Gajim
Type=Application
Categories=Network;InstantMessaging;
EOF
fi
if [[ -f dist/metadata/org.gajim.Gajim.svg ]]; then
  cp dist/metadata/org.gajim.Gajim.svg "$APPDIR/usr/share/icons/hicolor/scalable/apps/"
elif [[ -f src/gajim/data/icons/hicolor/scalable/apps/gajim.svg ]]; then
  cp src/gajim/data/icons/hicolor/scalable/apps/gajim.svg \
    "$APPDIR/usr/share/icons/hicolor/scalable/apps/org.gajim.Gajim.svg"
fi
ln -sf usr/share/applications/org.gajim.Gajim.desktop "$APPDIR/org.gajim.Gajim.desktop"
ln -sf usr/share/icons/hicolor/scalable/apps/org.gajim.Gajim.svg "$APPDIR/org.gajim.Gajim.svg"
if command -v rsvg-convert >/dev/null 2>&1; then
  rsvg-convert -w 256 -h 256 \
    "$APPDIR/usr/share/icons/hicolor/scalable/apps/org.gajim.Gajim.svg" \
    -o "$APPDIR/org.gajim.Gajim.png"
fi

# Wrapper binary for linuxdeploy entry point
cat > "$APPDIR/usr/bin/gajim" <<EOF
#!/bin/bash
HERE="\$(dirname "\$(readlink -f "\$0")")"
ROOT="\$(dirname "\$(dirname "\$HERE")")"
export PYTHONPATH="\${ROOT}/usr/lib/python${PY_VER}/site-packages:\${PYTHONPATH:-}"
export GI_TYPELIB_PATH="\${ROOT}/usr/lib/girepository-1.0:\${GI_TYPELIB_PATH:-}"
export LD_LIBRARY_PATH="\${ROOT}/usr/lib:\${ROOT}/usr/lib/${ARCH}-linux-gnu:\${LD_LIBRARY_PATH:-}"
export XDG_DATA_DIRS="\${ROOT}/usr/share:\${XDG_DATA_DIRS:-/usr/local/share:/usr/share}"
exec "\${ROOT}/usr/bin/python${PY_VER}" -c 'from gajim.main import run; raise SystemExit(run())'
EOF
chmod 755 "$APPDIR/usr/bin/gajim"

# Bundle a copy of the interpreter
cp -a "$(command -v python${PY_VER})" "$APPDIR/usr/bin/python${PY_VER}" || cp -a "$(command -v python3)" "$APPDIR/usr/bin/python${PY_VER}"

# AppRun
cat > "$APPDIR/AppRun" <<EOF
#!/bin/bash
HERE="\$(dirname "\$(readlink -f "\$0")")"
export PYTHONPATH="\${HERE}/usr/lib/python${PY_VER}/site-packages:\${PYTHONPATH:-}"
export GI_TYPELIB_PATH="\${HERE}/usr/lib/girepository-1.0:\${GI_TYPELIB_PATH:-}"
export LD_LIBRARY_PATH="\${HERE}/usr/lib:\${HERE}/usr/lib/${ARCH}-linux-gnu:\${LD_LIBRARY_PATH:-}"
export XDG_DATA_DIRS="\${HERE}/usr/share:\${XDG_DATA_DIRS:-/usr/local/share:/usr/share}"
exec "\${HERE}/usr/bin/python${PY_VER}" -c 'from gajim.main import run; raise SystemExit(run())' "\$@"
EOF
chmod 755 "$APPDIR/AppRun"

# Collect shared libraries via linuxdeploy (GTK plugin)
export DEPLOY_GTK_VERSION=4
# linuxdeploy AppImages need FUSE or extract-and-run
export APPIMAGE_EXTRACT_AND_RUN=1

"$linuxdeploy_bin" --appdir "$APPDIR" \
  --executable "$APPDIR/usr/bin/python${PY_VER}" \
  --executable "$APPDIR/usr/bin/gajim" \
  --desktop-file "$APPDIR/usr/share/applications/org.gajim.Gajim.desktop" \
  --icon-file "$APPDIR/usr/share/icons/hicolor/scalable/apps/org.gajim.Gajim.svg" \
  --plugin gtk \
  || true

# Explicitly add common GTK4 / Adw libs linuxdeploy may miss (GI dlopen)
LIBDIR="/usr/lib/${ARCH}-linux-gnu"
mkdir -p "$APPDIR/usr/lib/${ARCH}-linux-gnu"
for lib in \
  libgtk-4.so.1 libadwaita-1.so.0 libgtksourceview-5.so.0 \
  libgdk_pixbuf-2.0.so.0 libsoup-3.0.so.0
do
  if [[ -f "${LIBDIR}/${lib}" ]]; then
    cp -a "${LIBDIR}/${lib}"* "$APPDIR/usr/lib/${ARCH}-linux-gnu/" 2>/dev/null || true
  fi
done

rm -f "$OUT"
ARCH="$ARCH" "$appimagetool_bin" "$APPDIR" "$OUT"
chmod +x "$OUT"
echo "Built $OUT"
ls -lh "$OUT"
