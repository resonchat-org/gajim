# SPDX-FileCopyrightText: Contributors to Gajim <https://gajim.org/>
#
# SPDX-License-Identifier: GPL-3.0-only

from gi.repository import Adw
from gi.repository import Gdk
from gi.repository import GObject
from gi.repository import Gtk

from gajim.common import app
from gajim.common.i18n import _

from gajim.gtk.alert import ConfirmationAlertDialog
from gajim.gtk.const import MIN_WINDOW_HEIGHT
from gajim.gtk.const import MIN_WINDOW_WIDTH
from gajim.gtk.util.classes import SignalManager
from gajim.gtk.util.misc import get_ui_string
from gajim.gtk.util.window import get_app_window

_PROXY_TYPES: tuple[tuple[str, str], ...] = (
    ("http", "HTTP"),
    ("socks5", "SOCKS5"),
)


@Gtk.Template(string=get_ui_string("manage_proxies.ui"))
class ManageProxies(Adw.Dialog, SignalManager):
    __gtype_name__ = "ManageProxies"

    _proxy_list: Gtk.ListBox = Gtk.Template.Child()
    _add_proxy_button: Gtk.Button = Gtk.Template.Child()
    _remove_proxy_button: Gtk.Button = Gtk.Template.Child()
    _proxy_group: Adw.PreferencesGroup = Gtk.Template.Child()
    _settings_group: Adw.PreferencesGroup = Gtk.Template.Child()
    _proxyname_entry: Adw.EntryRow = Gtk.Template.Child()
    _proxytype_row: Adw.ComboRow = Gtk.Template.Child()
    _proxyhost_entry: Adw.EntryRow = Gtk.Template.Child()
    _proxyport_entry: Adw.EntryRow = Gtk.Template.Child()
    _useauth_switch: Adw.SwitchRow = Gtk.Template.Child()
    _proxyuser_entry: Adw.EntryRow = Gtk.Template.Child()
    _proxypass_entry: Adw.PasswordEntryRow = Gtk.Template.Child()

    def __init__(self, transient_for: Gtk.Window | None = None) -> None:
        Adw.Dialog.__init__(self)
        SignalManager.__init__(self)

        self._block_signal = False

        self.set_size_request(MIN_WINDOW_WIDTH, MIN_WINDOW_HEIGHT)
        self.set_content_width(480)
        self.set_content_height(600)
        self.set_follows_content_size(False)
        self.set_name("ManageProxies")

        self._proxytype_row.set_model(
            Gtk.StringList.new([label for _key, label in _PROXY_TYPES])
        )

        self._connect(self._proxy_list, "row-selected", self._on_proxy_selected)
        self._connect(self._add_proxy_button, "clicked", self._on_add_clicked)
        self._connect(self._remove_proxy_button, "clicked", self._on_remove_clicked)
        self._connect(self._proxyname_entry, "changed", self._on_name_changed)
        self._connect(self._proxytype_row, "notify::selected", self._on_type_changed)
        self._connect(self._proxyhost_entry, "changed", self._on_host_changed)
        self._connect(self._proxyport_entry, "changed", self._on_port_changed)
        self._connect(self._useauth_switch, "notify::active", self._on_useauth_changed)
        self._connect(self._proxyuser_entry, "changed", self._on_user_changed)
        self._connect(self._proxypass_entry, "changed", self._on_pass_changed)
        self._connect(self, "closed", self._on_closed)

        controller = Gtk.EventControllerKey()
        self._connect(controller, "key-pressed", self._on_key_pressed)
        self._proxy_list.add_controller(controller)

        self._fill_proxy_list()

    def _on_closed(self, _dialog: Adw.Dialog) -> None:
        preferences = get_app_window("Preferences")
        if preferences is not None:
            preferences.update_proxy_list()

        wizard = get_app_window("AccountWizard")
        if wizard is not None:
            wizard.update_proxy_list()

        self._disconnect_all()

    def _fill_proxy_list(self) -> None:
        self._proxy_list.remove_all()
        for name in app.settings.get_proxies():
            self._proxy_list.append(Adw.ActionRow(title=name))

    def _selected_row(self) -> Adw.ActionRow | None:
        row = self._proxy_list.get_selected_row()
        if isinstance(row, Adw.ActionRow):
            return row
        return None

    def _on_add_clicked(self, _button: Gtk.Button) -> None:
        proxies = app.settings.get_proxies()
        i = 1
        while "proxy" + str(i) in proxies:
            i += 1

        proxy_name = "proxy" + str(i)
        app.settings.add_proxy(proxy_name)
        row = Adw.ActionRow(title=proxy_name)
        self._proxy_list.append(row)
        self._proxy_list.select_row(row)

    def _on_remove_clicked(self, _button: Gtk.Button) -> None:
        self._remove_selected_proxy()

    def _remove_selected_proxy(self) -> None:
        if self._selected_row() is None:
            return

        ConfirmationAlertDialog(
            _("Remove Proxy?"),
            _("Do you want to remove this proxy?"),
            confirm_label=_("_Remove"),
            appearance="destructive",
            callback=self._on_remove_response,
        )

    def _on_remove_response(self) -> None:
        row = self._selected_row()
        if row is None:
            return

        name = row.get_title()
        self._proxy_list.remove(row)
        app.settings.remove_proxy(name)

    def _on_proxy_selected(
        self, _list: Gtk.ListBox, row: Gtk.ListBoxRow | None
    ) -> None:
        self._block_signal = True
        self._proxyname_entry.set_text("")
        self._proxyhost_entry.set_text("")
        self._proxyport_entry.set_text("")
        self._proxyuser_entry.set_text("")
        self._proxypass_entry.set_text("")
        self._useauth_switch.set_active(False)
        self._proxyuser_entry.set_sensitive(False)
        self._proxypass_entry.set_sensitive(False)
        self._select_type("http")

        if not isinstance(row, Adw.ActionRow):
            self._proxy_group.set_sensitive(False)
            self._settings_group.set_sensitive(False)
            self._remove_proxy_button.set_sensitive(False)
            self._block_signal = False
            return

        name = row.get_title()
        settings = app.settings.get_proxy_settings(name)
        useauth = bool(settings["useauth"])

        self._proxyname_entry.set_text(name)
        self._proxyhost_entry.set_text(str(settings["host"]))
        self._proxyport_entry.set_text(str(settings["port"]))
        self._proxyuser_entry.set_text(str(settings["user"]))
        self._proxypass_entry.set_text(str(settings["pass"]))
        self._select_type(str(settings["type"]))
        self._useauth_switch.set_active(useauth)
        self._proxyuser_entry.set_sensitive(useauth)
        self._proxypass_entry.set_sensitive(useauth)
        self._proxy_group.set_sensitive(True)
        self._settings_group.set_sensitive(True)
        self._remove_proxy_button.set_sensitive(True)
        self._block_signal = False

    def _on_key_pressed(
        self,
        _controller: Gtk.EventControllerKey,
        keyval: int,
        _keycode: int,
        _state: Gdk.ModifierType,
    ) -> bool:
        if keyval == Gdk.KEY_Delete:
            self._remove_selected_proxy()
            return Gdk.EVENT_STOP

        return Gdk.EVENT_PROPAGATE

    def _on_name_changed(self, entry: Adw.EntryRow) -> None:
        if self._block_signal:
            return

        row = self._selected_row()
        if row is None:
            return

        old_name = row.get_title()
        new_name = entry.get_text()
        if new_name == "":
            return
        if new_name == old_name:
            return

        app.settings.rename_proxy(old_name, new_name)
        row.set_title(new_name)

    def _on_type_changed(self, _row: Adw.ComboRow, _param: GObject.ParamSpec) -> None:
        selected = self._proxytype_row.get_selected()
        if selected >= len(_PROXY_TYPES):
            return
        self._save("type", _PROXY_TYPES[selected][0])

    def _on_host_changed(self, entry: Adw.EntryRow) -> None:
        self._save("host", entry.get_text())

    def _on_port_changed(self, entry: Adw.EntryRow) -> None:
        try:
            port = int(entry.get_text())
        except ValueError:
            port = 0
        self._save("port", port)

    def _on_useauth_changed(
        self, switch: Adw.SwitchRow, _param: GObject.ParamSpec
    ) -> None:
        useauth = switch.get_active()
        self._proxyuser_entry.set_sensitive(useauth)
        self._proxypass_entry.set_sensitive(useauth)
        self._save("useauth", useauth)

    def _on_user_changed(self, entry: Adw.EntryRow) -> None:
        self._save("user", entry.get_text())

    def _on_pass_changed(self, entry: Adw.EntryRow) -> None:
        self._save("pass", entry.get_text())

    def _save(self, setting: str, value: bool | int | str) -> None:
        if self._block_signal:
            return

        name = self._proxyname_entry.get_text()
        if name == "":
            return

        app.settings.set_proxy_setting(name, setting, value)

    def _select_type(self, type_: str) -> None:
        for index, (key, _label) in enumerate(_PROXY_TYPES):
            if key == type_:
                self._proxytype_row.set_selected(index)
                return
        self._proxytype_row.set_selected(0)
