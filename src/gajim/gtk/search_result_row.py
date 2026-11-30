# SPDX-FileCopyrightText: Contributors to Gajim <https://gajim.org/>
#
# SPDX-License-Identifier: GPL-3.0-only

from __future__ import annotations

import datetime as dt
import re

from gi.repository import Adw
from gi.repository import Gdk
from gi.repository import GLib
from gi.repository import Gtk
from nbxmpp import JID

from gajim.common import app
from gajim.common.client import Client
from gajim.common.const import AvatarSize
from gajim.common.i18n import _
from gajim.common.modules.contacts import BareContact
from gajim.common.modules.contacts import GroupchatContact
from gajim.common.modules.contacts import GroupchatParticipant
from gajim.common.modules.contacts import ResourceContact
from gajim.common.storage.archive.const import ChatDirection
from gajim.common.storage.archive.const import MessageType
from gajim.common.storage.archive.models import Message

from gajim.gtk.conversation.message_widget import MessageWidget
from gajim.gtk.util.classes import SignalManager
from gajim.gtk.util.misc import get_ui_string
from gajim.gtk.widgets import GdkRectangle


@Gtk.Template(string=get_ui_string("search_result_header.ui"))
class RowHeader(Gtk.Box):
    __gtype_name__ = "SearchResultHeader"

    _contact_name: Gtk.Label = Gtk.Template.Child()
    _date: Gtk.Label = Gtk.Template.Child()

    def __init__(
        self, account: str, jid: JID, local_timestamp: dt.datetime, *, show_name: bool
    ) -> None:
        Gtk.Box.__init__(self)

        format_string = app.settings.get("time_format")
        if local_timestamp.date() <= dt.datetime.today().date():
            format_string = "%a " + app.settings.get("date_format")
        if show_name:
            client = app.get_client(account)
            contact = client.get_module("Contacts").get_contact(jid)
            assert isinstance(
                contact, BareContact | GroupchatContact | GroupchatParticipant
            )
            self._contact_name.set_text(contact.name or "")
            self._contact_name.set_visible(True)
        self._date.set_text(local_timestamp.strftime(format_string))


@Gtk.Template(string=get_ui_string("search_result_menu.ui"))
class SearchResultMenu(Gtk.Popover):
    __gtype_name__ = "SearchResultMenu"

    copy_button: Gtk.Button = Gtk.Template.Child()
    quote_button: Gtk.Button = Gtk.Template.Child()


@Gtk.Template(string=get_ui_string("search_result_row.ui"))
class ResultRow(Gtk.ListBoxRow, SignalManager):
    __gtype_name__ = "SearchResultRow"

    _grid: Gtk.Grid = Gtk.Template.Child()
    _avatar: Gtk.Image = Gtk.Template.Child()
    _name_label: Gtk.Label = Gtk.Template.Child()
    _time_label: Gtk.Label = Gtk.Template.Child()

    def __init__(self, message: Message, highlight: re.Pattern[str] | None) -> None:
        Gtk.ListBoxRow.__init__(self)
        SignalManager.__init__(self)

        self._context_menu: SearchResultMenu | None = None

        self._client = self._get_client(str(message.account.jid))
        self.account = self._client.account

        self.message = message
        self.remote_jid = message.remote.jid
        self.local_timestamp = message.timestamp.astimezone()
        direction = ChatDirection(message.direction)
        is_groupchat = message.type == MessageType.GROUPCHAT

        jid = message.remote.jid
        if direction == ChatDirection.OUTGOING:
            jid = self._client.jid

        self.contact = self._client.get_module("Contacts").get_contact(
            jid, groupchat=is_groupchat
        )
        assert isinstance(
            self.contact, BareContact | GroupchatContact | GroupchatParticipant
        )

        contact_name = self.contact.name
        if is_groupchat:
            contact_name = message.resource or self.remote_jid.localpart
            assert contact_name is not None

        self._avatar.set_pixel_size(AvatarSize.ROSTER)
        self._avatar.set_from_paintable(self._get_avatar(direction, contact_name))
        self._time_label.set_text(
            self.local_timestamp.strftime(app.settings.get("time_format"))
        )
        self._name_label.set_text(contact_name)

        text = message.text
        assert text is not None

        self._message_widget = MessageWidget(
            self.account, selectable=False, highlight=highlight
        )
        self._message_widget.add_with_styling(text, nickname=contact_name)

        self._grid.attach(self._message_widget, 1, 1, 2, 1)

        gesture = Gtk.GestureClick(
            button=Gdk.BUTTON_SECONDARY,
            propagation_phase=Gtk.PropagationPhase.CAPTURE,
        )
        self._connect(gesture, "pressed", self._on_context_menu, text)
        self.add_controller(gesture)

        self._show_source_id: int | None = GLib.timeout_add(100, self._show_result)

    def _on_context_menu(
        self, gesture: Gtk.GestureClick, _n_press: int, x: float, y: float, text: str
    ) -> None:
        if self._context_menu is None:
            self._create_context_menu(text)
        assert self._context_menu is not None
        self._context_menu.quote_button.set_sensitive(
            app.window.get_control().has_active_chat()
        )
        gesture.set_state(Gtk.EventSequenceState.CLAIMED)
        self._context_menu.set_pointing_to(GdkRectangle(x=int(x), y=int(y)))
        self._context_menu.popup()

    def _create_context_menu(self, text: str) -> None:
        self._context_menu = SearchResultMenu()
        self._connect(
            self._context_menu.copy_button, "clicked", self._copy_message, text
        )
        self._connect(
            self._context_menu.quote_button, "clicked", self._quote_message, text
        )
        self._context_menu.set_parent(self)
        self._connect(self._context_menu, "map", self._on_context_menu_mapped)
        self._connect(self._context_menu, "unmap", self._on_context_menu_unmapped)

    def _on_context_menu_mapped(self, _popover: Gtk.Popover) -> None:
        self.add_css_class("context-menu-open")

    def _on_context_menu_unmapped(self, _popover: Gtk.Popover) -> None:
        self.remove_css_class("context-menu-open")

    def _copy_message(self, _button: Gtk.Button, text: str) -> None:
        assert self._context_menu is not None
        self._context_menu.popdown()
        self.get_clipboard().set(text)
        overlay = self.get_ancestor(Adw.ToastOverlay)
        assert isinstance(overlay, Adw.ToastOverlay)
        overlay.add_toast(Adw.Toast(title=_("Message copied to clipboard"), timeout=2))

    def _quote_message(self, _button: Gtk.Button, text: str) -> None:
        assert self._context_menu is not None
        self._context_menu.popdown()
        app.window.quote_in_current_chat(text)

    def _show_result(self) -> bool:
        self._show_source_id = None
        self.remove_css_class("opacity-0")
        return GLib.SOURCE_REMOVE

    def set_highlight(self, pattern: re.Pattern[str] | None) -> None:
        self._message_widget.set_highlight(pattern)

    def run_destroy(self) -> None:
        if self._context_menu is not None:
            self._context_menu.popdown()
            self._context_menu.unparent()
            self._context_menu = None
        self._disconnect_all()
        if self._show_source_id is not None:
            GLib.source_remove(self._show_source_id)
            self._show_source_id = None
        app.check_finalize(self)

    def _get_client(self, account_jid: str) -> Client:
        for client in app.get_clients():
            if client.is_own_jid(account_jid):
                return client

        raise ValueError("Unable to find account: %s" % account_jid)

    def _get_avatar(self, direction: ChatDirection, name: str) -> Gdk.Texture | None:
        scale = self.get_scale_factor()
        if isinstance(self.contact, GroupchatContact):
            contact = self.contact.get_resource(name)
            return contact.get_avatar(AvatarSize.ROSTER, scale, add_show=False)

        if direction == ChatDirection.OUTGOING:
            contact = self._client.get_own_contact()
        else:
            contact = self.contact

        assert not isinstance(contact, GroupchatContact | ResourceContact)
        return contact.get_avatar(AvatarSize.ROSTER, scale, add_show=False)
