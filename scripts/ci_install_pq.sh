#!/usr/bin/env bash
# SPDX-FileCopyrightText: ResonChat contributors
# SPDX-License-Identifier: GPL-3.0-only
#
# Install vendor PQ stack into the active Python environment:
#   vendor/python-nbxmpp + maturin-built omemo_pq (+ omemo-dr from PyPI).
#
# Usage (from repo root, or any cwd):
#   ./scripts/ci_install_pq.sh
#   PYTHON=python3.13 ./scripts/ci_install_pq.sh
#
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PYTHON="${PYTHON:-python3}"
export PATH="${HOME}/.cargo/bin:${PATH}"

if [[ ! -d "$ROOT/vendor/python-nbxmpp/nbxmpp" ]] || [[ ! -d "$ROOT/vendor/pq-omemo-2/python" ]]; then
  echo "Missing vendor submodules. Run: git submodule update --init --recursive" >&2
  exit 1
fi

if ! command -v rustc >/dev/null 2>&1; then
  echo "rustc is required on PATH (install rustup)" >&2
  exit 1
fi

if ! command -v protoc >/dev/null 2>&1; then
  echo "protoc is required on PATH" >&2
  exit 1
fi

# Allow installing into the runner's user site when no venv is active.
export PIP_BREAK_SYSTEM_PACKAGES="${PIP_BREAK_SYSTEM_PACKAGES:-1}"

pip_install() {
  "$PYTHON" -m pip install --upgrade "$@"
}

if ! command -v maturin >/dev/null 2>&1; then
  pip_install 'maturin>=1.4,<2.0'
fi

echo "==> pip install omemo-dr (PyPI)"
pip_install 'omemo-dr>=1.2.0,<2.0.0'

echo "==> pip install vendor/python-nbxmpp"
pip_install "$ROOT/vendor/python-nbxmpp"

echo "==> maturin build + pip install omemo_pq"
WHEEL_DIR="$(mktemp -d "${TMPDIR:-/tmp}/omemo-pq-wheels.XXXXXX")"
cleanup_wheels() { rm -rf "$WHEEL_DIR"; }
trap cleanup_wheels EXIT

(
  cd "$ROOT/vendor/pq-omemo-2/python"
  env -u CONDA_PREFIX maturin build --release \
    --interpreter "$PYTHON" \
    -o "$WHEEL_DIR"
)
pip_install "$WHEEL_DIR"/omemo_pq-*.whl

# Avoid importing nbxmpp here: it requires GI Soup typelibs which CI images
# may not have installed yet (packaging scripts install them separately).
"$PYTHON" -c "import omemo_pq, omemo_dr; import importlib.util as u; assert u.find_spec('nbxmpp'); print('PQ stack OK', omemo_pq.__version__)"
