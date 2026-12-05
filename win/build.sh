#!/usr/bin/env bash

# SPDX-FileCopyrightText: Contributors to Gajim <https://gajim.org/>
#
# SPDX-License-Identifier: GPL-3.0-only

DIR="$( cd "$( dirname "$0" )" && pwd )"
source "$DIR"/_base.sh

function main {
    set_build_root
    install_pre_deps
    create_root
    install_mingw_deps
    install_python_deps
    post_install_deps
    install_gajim
    cleanup_install
    build_exe_installer
    # GitHub Release builds only need NSIS setup + portable (set SKIP_MSIX=1).
    if [[ "${SKIP_MSIX:-0}" != "1" ]]; then
        build_msix_installer
    fi
}

main "$@";
