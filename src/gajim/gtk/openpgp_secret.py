# SPDX-FileCopyrightText: Contributors to Gajim <https://gajim.org/>
#
# SPDX-License-Identifier: GPL-3.0-only

from __future__ import annotations

from pathlib import Path

from gi.repository import Adw
from gi.repository import GLib
from gi.repository import GObject
from gi.repository import Gtk

from gajim.common import app
from gajim.common import passwords
from gajim.common.helpers import generate_qr_code
from gajim.plugins.plugins_i18n import _

from gajim.gtk.assistant import AssistantPage
from gajim.gtk.const import MIN_WINDOW_WIDTH
from gajim.gtk.filechoosers import FileChooserButton
from gajim.gtk.preference.widgets import CopyButton
from gajim.gtk.util.classes import SignalManager
from gajim.gtk.util.misc import get_ui_string


class OpenPGPSecret(Adw.Dialog, SignalManager):
    def __init__(self, account: str) -> None:
        Adw.Dialog.__init__(
            self,
            content_width=480,
            content_height=520,
            follows_content_size=False,
        )
        SignalManager.__init__(self)
        self.set_size_request(MIN_WINDOW_WIDTH, 480)

        self.set_name("OpenPGPSecret")
        self.account = account

        self._unlock_page = UnlockPage(account)
        self._share_page = SharePage(account)
        self._nav = Adw.NavigationView()
        self._nav.add(self._make_page(self._unlock_page, "unlock"))
        self._nav.add(self._make_page(self._share_page, "share"))
        self.set_child(self._nav)
        self._connect(self, "closed", self._on_closed)

        condition = Adw.BreakpointCondition.parse("max-width: 450px")
        assert condition is not None
        narrow = Adw.Breakpoint.new(condition)
        narrow.add_setter(
            self._share_page.qr_code_image,
            "pixel-size",
            GObject.Value(GObject.TYPE_INT, 180),
        )
        self.add_breakpoint(narrow)

    def _make_page(self, page: AssistantPage, tag: str) -> Adw.NavigationPage:
        button = Gtk.Button(label=_("Unlock") if tag == "unlock" else _("Close"))
        if tag == "unlock":
            button.add_css_class("suggested-action")
            self._connect(button, "clicked", self._on_unlock_clicked)
            self.set_default_widget(button)
        else:
            self._connect(button, "clicked", self._on_close_clicked)

        buttons = Gtk.Box(
            spacing=12,
            halign=Gtk.Align.END,
            margin_start=12,
            margin_end=12,
            margin_top=6,
            margin_bottom=12,
        )
        buttons.append(button)

        toolbar = Adw.ToolbarView(content=page)
        toolbar.add_top_bar(Adw.HeaderBar())
        toolbar.add_bottom_bar(buttons)
        return Adw.NavigationPage(title=page.title, tag=tag, child=toolbar)

    def _on_unlock_clicked(self, _button: Gtk.Button) -> None:
        if not self._unlock_page.check_unlock():
            return

        self._share_page.generate()
        self._nav.push_by_tag("share")

    def _on_close_clicked(self, _button: Gtk.Button) -> None:
        self.close()

    def _on_closed(self, _dialog: Adw.Dialog) -> None:
        self._disconnect_all()
        self._unlock_page.run_destroy()
        self._share_page.run_destroy()
        app.check_finalize(self)


@Gtk.Template(string=get_ui_string("openpgp/unlock.ui"))
class UnlockPage(AssistantPage):
    __gtype_name__ = "OpenPGPUnlock"

    _password_entry: Gtk.PasswordEntry = Gtk.Template.Child()
    _warning_box: Gtk.Box = Gtk.Template.Child()
    _warning_label: Gtk.Label = Gtk.Template.Child()

    def __init__(self, account: str) -> None:
        AssistantPage.__init__(self)
        self.title = _("Enter Password to Unlock")
        self.complete = True

        self._cur_password = passwords.get_password(account)

        self._connect(self._password_entry, "changed", self._on_changed)

    def _on_changed(self, _password_entry: Gtk.PasswordEntry) -> None:
        if self._cur_password is None:
            self.set_warning(_("No account password found, unlocking not possible"))
            self.set_complete(False)
            return

        self.set_warning(None)

    def check_unlock(self) -> bool:
        cur_password = self._password_entry.get_text()
        if cur_password != self._cur_password:
            self.set_warning(_("Password incorrect"))
            return False

        self.set_warning(None)
        return True

    def set_warning(self, text: str | None) -> None:
        self._warning_label.set_text(text or "")
        self._warning_box.set_visible(bool(text))

    def run_destroy(self) -> None:
        self._disconnect_all()
        app.check_finalize(self)

    def get_visible_buttons(self) -> list[str]:
        return ["close", "unlock"]

    def get_default_button(self) -> str:
        return "unlock"


@Gtk.Template(string=get_ui_string("openpgp/secret_share.ui"))
class SharePage(AssistantPage):
    __gtype_name__ = "OpenPGPSecretShare"

    _toast_overlay: Adw.ToastOverlay = Gtk.Template.Child()
    _box: Gtk.Box = Gtk.Template.Child()
    _key_label: Gtk.Label = Gtk.Template.Child()
    _copy_button: CopyButton = Gtk.Template.Child()
    _hint_label: Gtk.Label = Gtk.Template.Child()
    _qr_code_image: Gtk.Image = Gtk.Template.Child()

    @property
    def qr_code_image(self) -> Gtk.Image:
        return self._qr_code_image

    def __init__(self, account: str) -> None:
        AssistantPage.__init__(self)
        self.set_valign(Gtk.Align.FILL)

        self.title = _("Share Secret Key")
        self.complete = True

        self._client = app.get_client(account)

        self._file_chooser_button = FileChooserButton(
            path=Path.home() / f"{self._client.account}-private.key",
            mode="save",
            label=_("Export…"),
            icon_name="lucide-file-down-symbolic",
        )
        self._box.append(self._file_chooser_button)
        self._connect(self._file_chooser_button, "path-picked", self._on_path_picked)
        self._connect(self._copy_button, "clicked", self._on_copy_clicked)

    def generate(self) -> None:
        share_uri = self._client.get_module("OpenPGP").get_secret_share_uri()
        backup_password = self._client.get_module("OpenPGP").get_backup_password()

        if share_uri is None or backup_password is None:
            self._key_label.set_text(_("No key found"))
            self._copy_button.set_sensitive(False)
            self._hint_label.set_visible(False)

            self._qr_code_image.set_visible(False)
            self._qr_code_image.set_from_paintable(None)

        else:
            self._key_label.set_text(backup_password)
            self._copy_button.set_sensitive(True)
            self._hint_label.set_visible(True)

            texture = generate_qr_code(share_uri)
            self._qr_code_image.set_visible(True)
            self._qr_code_image.set_from_paintable(texture)

    def _on_copy_clicked(self, _button: CopyButton) -> None:
        app.window.get_clipboard().set(self._key_label.get_text())
        self._toast_overlay.add_toast(
            Adw.Toast(title=_("Backup password copied"), timeout=1)
        )

    def _on_path_picked(self, button: Gtk.Button, paths: list[Path]) -> None:
        exported_key = self._client.get_module("OpenPGP").export_secret_key()
        if exported_key is None or not paths:
            return

        paths[0].write_text(exported_key)

        toast = Adw.Toast(
            title=_("Key has been saved"),
            timeout=5,
            button_label=_("Open Folder"),
            action_name="app.open-folder",
            action_target=GLib.Variant("s", str(paths[0])),
        )
        self._toast_overlay.add_toast(toast)

    def run_destroy(self) -> None:
        self._disconnect_all()
        self._file_chooser_button.run_destroy()
        app.check_finalize(self)

    def get_visible_buttons(self) -> list[str]:
        return ["close"]

    def get_default_button(self) -> str:
        return "close"
