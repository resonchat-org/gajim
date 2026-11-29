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

from gajim.gtk.util.classes import SignalManager
from gajim.gtk.widgets import AccountBadgeBar


class SearchContactFilter(Gtk.Box, SignalManager):
    __gtype_name__ = "SearchContactFilter"
    __gsignals__ = {
        "contact-changed": (GObject.SignalFlags.RUN_LAST, None, ()),
    }

    def __init__(self) -> None:
        Gtk.Box.__init__(self, halign=Gtk.Align.START, spacing=6, has_tooltip=True)
        SignalManager.__init__(self)

        self._account: str | None = None
        self._jid: JID | None = None

        self._account_bar = AccountBadgeBar()
        self._name_label = Gtk.Label(
            ellipsize=Pango.EllipsizeMode.END, max_width_chars=24
        )
        self.append(self._account_bar)
        self.append(self._name_label)

        self._connect(self, "query-tooltip", self._on_query_tooltip)
        self.select(None, None)

    def run_destroy(self) -> None:
        self._disconnect_all()
        self.set_has_tooltip(False)
        app.check_finalize(self)

    def get_contact(self) -> tuple[str | None, JID | None]:
        return self._account, self._jid

    def select(self, account: str | None, jid: JID | None) -> None:
        if account not in app.settings.get_active_accounts():
            account = None
            jid = None

        self._account = account
        self._jid = jid

        if account is None or jid is None:
            self._account_bar.set_visible(False)
            self._name_label.set_text(_("All Contacts"))
        else:
            self._account_bar.set_account(account, str(jid))
            self._account_bar.set_visible(app.app.multi_account_mode)
            self._name_label.set_text(_get_contact_name(account, jid))

        self.emit("contact-changed")

    def _on_query_tooltip(
        self,
        _widget: Gtk.Box,
        _x: int,
        _y: int,
        _keyboard_mode: bool,
        tooltip: Gtk.Tooltip,
    ) -> bool:
        if self._account is None or self._jid is None:
            return False
        return self._account_bar.on_query_tooltip(
            _widget, _x, _y, _keyboard_mode, tooltip
        )


def _get_contact_name(account: str, jid: JID) -> str:
    client = app.get_client(account)
    if jid == client.jid:
        return _("Note to myself")

    contact = client.get_module("Contacts").get_contact(jid)
    assert not isinstance(contact, ResourceContact)
    return contact.name
