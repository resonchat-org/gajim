# SPDX-FileCopyrightText: Contributors to Gajim <https://gajim.org/>
#
# SPDX-License-Identifier: GPL-3.0-only

from __future__ import annotations

from gi.repository import GObject
from gi.repository import Gtk
from gi.repository import Pango
from nbxmpp import JID

from gajim.common import app
from gajim.common.i18n import _
from gajim.common.modules.contacts import ResourceContact

from gajim.gtk.start_chat import ContactListItem
from gajim.gtk.start_chat import ContactListItemKind
from gajim.gtk.start_chat import ContactListView
from gajim.gtk.start_chat import get_contact_list_model
from gajim.gtk.util.classes import SignalManager
from gajim.gtk.widgets import AccountBadge


class SearchContactFilter(Gtk.MenuButton, SignalManager):
    __gtype_name__ = "SearchContactFilter"
    __gsignals__ = {
        "contact-changed": (GObject.SignalFlags.RUN_LAST, None, (bool,)),
    }

    def __init__(self) -> None:
        Gtk.MenuButton.__init__(
            self,
            halign=Gtk.Align.START,
            can_shrink=True,
            has_tooltip=True,
        )
        SignalManager.__init__(self)

        self._account: str | None = None
        self._jid: JID | None = None
        self._contact_view: ContactListView | None = None

        self._account_badge = AccountBadge()
        self._account_badge.set_halign(Gtk.Align.START)
        self._tooltip_jid = Gtk.Label(
            xalign=0, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR, max_width_chars=48
        )
        self._contact_tooltip = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self._contact_tooltip.append(self._account_badge)
        self._contact_tooltip.append(self._tooltip_jid)
        self._account_bar = Gtk.Box(valign=Gtk.Align.CENTER, height_request=14)
        self._name_label = Gtk.Label(
            ellipsize=Pango.EllipsizeMode.END, max_width_chars=24
        )
        label_box = Gtk.Box(spacing=6)
        label_box.append(self._account_bar)
        label_box.append(self._name_label)
        self.set_child(label_box)

        self._search_entry = Gtk.SearchEntry(placeholder_text=_("Search contacts…"))
        self._connect(self._search_entry, "search-changed", self._on_search_changed)
        self._connect(self._search_entry, "activate", self._on_search_activate)

        self._scrolled = Gtk.ScrolledWindow(
            hscrollbar_policy=Gtk.PolicyType.NEVER,
            propagate_natural_height=True,
            max_content_height=400,
            width_request=320,
        )

        popover_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        popover_box.append(self._search_entry)
        popover_box.append(self._scrolled)

        self.set_popover(Gtk.Popover(child=popover_box))
        self._connect(self, "notify::active", self._on_menu_button_active)
        self._connect(self, "query-tooltip", self._on_query_tooltip)

        self.select(None, None)

    def run_destroy(self) -> None:
        self._clear_contact_view()
        self._disconnect_all()
        self.set_popover(None)
        self.set_has_tooltip(False)
        self._account_badge.run_destroy()
        app.check_finalize(self)

    def _clear_contact_view(self) -> None:
        view = self._contact_view
        if view is None:
            return

        self._contact_view = None
        self._disconnect_object(view)
        view.run_destroy()
        self._scrolled.set_child(None)

    def get_contact(self) -> tuple[str | None, JID | None]:
        return self._account, self._jid

    def select(
        self, account: str | None, jid: JID | None, *, refresh_results: bool = False
    ) -> None:
        if account not in app.settings.get_active_accounts():
            account = None
            jid = None

        changed = (account, jid) != (self._account, self._jid)
        self._account = account
        self._jid = jid

        if account is None or jid is None:
            self._account_badge.set_visible(False)
            self._account_bar.set_visible(False)
            self._name_label.set_text(_("All Contacts"))
            self._tooltip_jid.set_text("")
        else:
            self._account_badge.set_account(account)
            self._account_badge.set_visible(True)
            self._tooltip_jid.set_text(str(jid))
            self._account_bar.set_css_classes(
                ["account-identifier-bar", app.css_config.get_dynamic_class(account)]
            )
            self._account_bar.set_visible(app.app.multi_account_mode)
            self._name_label.set_text(_get_contact_name(account, jid))

        if changed:
            self.emit("contact-changed", refresh_results)

    def _on_query_tooltip(
        self,
        _button: Gtk.MenuButton,
        _x: int,
        _y: int,
        _keyboard_mode: bool,
        tooltip: Gtk.Tooltip,
    ) -> bool:
        if self._account is None or self._jid is None:
            tooltip.set_custom(None)
            tooltip.set_text(_("Select Contact"))
        else:
            tooltip.set_custom(self._contact_tooltip)
        return True

    def _on_menu_button_active(
        self, menu_button: Gtk.MenuButton, _param: GObject.ParamSpec
    ) -> None:
        if not menu_button.get_active():
            return

        self._clear_contact_view()
        scale = self.get_scale_factor()
        model = get_contact_list_model(scale)
        shortcuts = [ContactListItemKind.ALL_CONTACTS]
        if app.window.get_control().has_active_chat():
            shortcuts.append(ContactListItemKind.CURRENT_CHAT)
        for kind in shortcuts:
            model.append(ContactListItem("", None, None, None, scale, False, kind=kind))

        self._contact_view = ContactListView(model, context_menu=False)
        self._contact_view.set_single_click_activate(True)
        self._connect(self._contact_view, "activate", self._on_contact_activated)
        self._scrolled.set_child(self._contact_view)

        self._search_entry.set_text("")
        self._search_entry.grab_focus()

    def _on_search_changed(self, entry: Gtk.SearchEntry) -> None:
        if self._contact_view is not None:
            self._contact_view.set_search(entry.get_text())

    def _on_search_activate(self, _entry: Gtk.SearchEntry) -> None:
        if self._contact_view is None:
            return

        position = self._contact_view.get_selected()
        if position != Gtk.INVALID_LIST_POSITION:
            self._contact_view.emit("activate", position)

    def _on_contact_activated(self, view: ContactListView, position: int) -> None:
        item = view.get_listitem(position)
        if item.kind is ContactListItemKind.ALL_CONTACTS:
            self.select(None, None, refresh_results=True)
        elif item.kind is ContactListItemKind.CURRENT_CHAT:
            contact = app.window.get_control().get_contact()
            if (
                contact is not None
                and contact.account in app.settings.get_active_accounts()
            ):
                self.select(contact.account, contact.jid, refresh_results=True)
        else:
            self.select(item.account, JID.from_string(item.jid), refresh_results=True)
        self.popdown()


def _get_contact_name(account: str, jid: JID) -> str:
    client = app.get_client(account)
    if jid == client.jid:
        return _("Note to myself")

    contact = client.get_module("Contacts").get_contact(jid)
    assert not isinstance(contact, ResourceContact)
    return contact.name
