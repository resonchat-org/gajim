#!/usr/bin/env bash
# SPDX-FileCopyrightText: ResonChat contributors
# SPDX-License-Identifier: GPL-3.0-only
#
# Build an amd64 gajim-nightly .deb that bundles gajim + vendor nbxmpp +
# omemo_pq (+ omemo-dr). System GTK4 / PyGObject remain Depends.
#
# Usage (Ubuntu 24.04+):
#   ./packaging/build-deb.sh [version]
#   # → packaging/gajim-nightly_<version>_amd64.deb
#
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

VERSION="${1:-}"
if [[ -z "$VERSION" ]]; then
  VERSION="$(python3 -c "import tomllib; print(tomllib.load(open('pyproject.toml','rb')).get('project',{}).get('version',''))" 2>/dev/null || true)"
fi
if [[ -z "$VERSION" ]]; then
  VERSION="$(python3 -c "from importlib.metadata import version; print(version('gajim'))" 2>/dev/null || true)"
fi
if [[ -z "$VERSION" ]]; then
  VERSION="$(git describe --tags --always | sed 's/^v//')"
fi
# Debian version: no leading v, replace underscores
DEB_VERSION="${VERSION#v}"
DEB_VERSION="${DEB_VERSION//_/-}"

export PATH="${HOME}/.cargo/bin:${PATH}"
PYTHON="${PYTHON:-python3}"

echo "==> Building gajim-nightly ${DEB_VERSION} amd64 deb"

sudo apt-get update
sudo apt-get install -y --no-install-recommends \
  build-essential debhelper dh-python python3-all python3-pip python3-setuptools \
  python3-gi python3-gi-cairo python3-cairo \
  gettext libglib2.0-dev \
  gir1.2-gtk-4.0 gir1.2-gtksource-5 gir1.2-adw-1 gir1.2-soup-3.0 \
  gir1.2-gstreamer-1.0 gir1.2-gst-plugins-base-1.0 \
  protobuf-compiler curl unzip

"$ROOT/scripts/ci_install_pq.sh"
"$PYTHON" -m pip install --upgrade build wheel
"$PYTHON" ./make.py build

STAGE="$ROOT/packaging/_deb_root"
rm -rf "$STAGE"
mkdir -p "$STAGE/DEBIAN" \
  "$STAGE/usr/lib/python3/dist-packages" \
  "$STAGE/usr/share/applications" \
  "$STAGE/usr/share/metainfo" \
  "$STAGE/usr/share/icons/hicolor/scalable/apps" \
  "$STAGE/usr/bin"

# Install Python packages into staged dist-packages
PIP_TARGET="$STAGE/usr/lib/python3/dist-packages"
WHEEL_DIR="$ROOT/packaging/_wheels"
rm -rf "$WHEEL_DIR"
mkdir -p "$WHEEL_DIR"
(
  cd "$ROOT/vendor/pq-omemo-2/python"
  env -u CONDA_PREFIX maturin build --release -o "$WHEEL_DIR"
)
# --target cannot see system python3-gi / python3-cairo (deb Depends). Skip
# building those from sdist; install pure-python deps + gajim --no-deps, then
# force vendor PQ stack (pip may otherwise pull PyPI nbxmpp).
"$PYTHON" -m pip install --upgrade --target="$PIP_TARGET" \
  --find-links="$WHEEL_DIR" \
  'cryptography>=43.0.0' css-parser 'emoji>=2.6.0' 'httpx2[http2,socks]' keyring \
  'omemo-dr>=1.2.0,<2.0.0' packaging 'pillow>=9.1.0' 'precis-i18n>=1.0.0' \
  'pysequoia>=0.1.33' 'qrcode>=7.3.1' 'SQLAlchemy>=2.0.0' truststore
"$PYTHON" -m pip install --upgrade --target="$PIP_TARGET" \
  --find-links="$WHEEL_DIR" --no-deps \
  "$ROOT"
"$PYTHON" -m pip install --upgrade --target="$PIP_TARGET" --force-reinstall --no-deps \
  "$ROOT/vendor/python-nbxmpp" \
  "$WHEEL_DIR"/omemo_pq-*.whl

cat > "$STAGE/usr/bin/gajim" <<'EOF'
#!/usr/bin/python3
from gajim.main import run
run()
EOF
cat > "$STAGE/usr/bin/gajim-remote" <<'EOF'
#!/usr/bin/python3
from gajim.remote import run
run()
EOF
chmod 755 "$STAGE/usr/bin/gajim" "$STAGE/usr/bin/gajim-remote"

# Desktop / icons / metainfo from make.py build output
if [[ -d dist/metadata ]]; then
  cp -f dist/metadata/org.gajim.Gajim.desktop "$STAGE/usr/share/applications/" 2>/dev/null || true
  cp -f dist/metadata/org.gajim.Gajim.metainfo.xml "$STAGE/usr/share/metainfo/" 2>/dev/null || true
  cp -f dist/metadata/org.gajim.Gajim.svg "$STAGE/usr/share/icons/hicolor/scalable/apps/" 2>/dev/null || true
  cp -f dist/metadata/org.gajim.Gajim-symbolic.svg "$STAGE/usr/share/icons/hicolor/scalable/apps/" 2>/dev/null || true
fi

# Strip .dist-info RECORD noise is fine; compute installed size
INSTALLED_SIZE="$(du -sk "$STAGE" | cut -f1)"

cat > "$STAGE/DEBIAN/control" <<EOF
Package: gajim-nightly
Version: ${DEB_VERSION}
Architecture: amd64
Maintainer: ResonChat contributors <noreply@resonchat.org>
Installed-Size: ${INSTALLED_SIZE}
Depends: python3 (>= 3.12), python3-gi (>= 3.42), python3-gi-cairo, gir1.2-gtk-4.0, gir1.2-gtksource-5, gir1.2-adw-1, gir1.2-gstreamer-1.0, gir1.2-gst-plugins-base-1.0, gir1.2-pango-1.0, desktop-file-utils
Recommends: ca-certificates, fonts-noto-color-emoji, gstreamer1.0-plugins-good, gstreamer1.0-libav, gstreamer1.0-gtk4, notification-daemon
Breaks: gajim
Replaces: gajim-default-nightly
Section: net
Priority: optional
Homepage: https://github.com/resonchat-org/gajim
Description: Fully-featured XMPP chat client (ResonChat PQ OMEMO2 build)
 Gajim with post-quantum OMEMO2 support. Bundles python-nbxmpp (PQ fork)
 and omemo-pq; requires system GTK4 / PyGObject.
EOF

OUT="$ROOT/packaging/gajim-nightly_${DEB_VERSION}_amd64.deb"
dpkg-deb --root-owner-group --build "$STAGE" "$OUT"
echo "Built $OUT"
ls -lh "$OUT"
