# SPDX-FileCopyrightText: Contributors to Gajim <https://gajim.org/>
#
# SPDX-License-Identifier: GPL-3.0-only

from unittest.mock import MagicMock

from gi.repository import Adw

from gajim.common import app
from tests.gtk import util

from gajim.gtk.workspace_dialog import WorkspaceDialog

ACCOUNT = "test"

util.init_settings()
app.settings.get_workspace_count = MagicMock(return_value=2)

window = Adw.Window(default_width=360, default_height=480)
dialog = WorkspaceDialog()
window.present()
dialog.present(window)

util.run_app()
