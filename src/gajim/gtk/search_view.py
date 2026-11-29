# SPDX-FileCopyrightText: Contributors to Gajim <https://gajim.org/>
#
# SPDX-License-Identifier: GPL-3.0-only

from __future__ import annotations

import datetime as dt
import itertools
import re
from collections.abc import Callable
from collections.abc import Generator
from collections.abc import Iterator
from dataclasses import dataclass
from enum import auto
from enum import Enum

from gi.repository import Adw
from gi.repository import Gdk
from gi.repository import Gio
from gi.repository import GLib
from gi.repository import GObject
from gi.repository import Gtk
from gi.repository import Pango
from nbxmpp import JID

from gajim.common import app
from gajim.common import ged
from gajim.common.client import Client
from gajim.common.const import AvatarSize
from gajim.common.contact_model import ContactIdentity
from gajim.common.contact_model import get_search_identities
from gajim.common.events import AccountDisabled
from gajim.common.events import AccountEnabled
from gajim.common.ged import EventHelper
from gajim.common.i18n import _
from gajim.common.modules.contacts import BareContact
from gajim.common.modules.contacts import GroupchatContact
from gajim.common.modules.contacts import GroupchatParticipant
from gajim.common.modules.contacts import ResourceContact
from gajim.common.storage.archive.const import ChatDirection
from gajim.common.storage.archive.const import MessageType
from gajim.common.storage.archive.models import Message

from gajim.gtk.alert import ConfirmationAlertDialog
from gajim.gtk.builder import get_builder
from gajim.gtk.conversation.message_widget import MessageWidget
from gajim.gtk.search_contact_filter import SearchContactFilter
from gajim.gtk.search_user_filter import SearchUserFilterWindow
from gajim.gtk.search_user_filter import SearchUserListItem
from gajim.gtk.search_user_filter import SearchUserListView
from gajim.gtk.shortcut_manager import ShortcutPressGuard
from gajim.gtk.util.classes import SignalManager
from gajim.gtk.util.misc import convert_py_to_glib_datetime
from gajim.gtk.util.misc import iterate_children
from gajim.gtk.util.misc import iterate_listbox_children
from gajim.gtk.util.misc import iterate_widget_tree
from gajim.gtk.widgets import GdkRectangle

CSS_CLASS_FIELD_MISSING = "field-missing"


class PlaceholderMode(Enum):
    INITIAL = "initial"
    SEARCHING = "searching"
    NO_RESULTS = "no_results"


class SearchView(Gtk.Box, SignalManager, EventHelper):
    __gtype_name__ = "SearchView"

    __gsignals__ = {
        "hide-search": (GObject.SignalFlags.RUN_FIRST, None, ()),
        "pop-out": (GObject.SignalFlags.RUN_FIRST, None, ()),
    }

    def __init__(self) -> None:
        Gtk.Box.__init__(self, hexpand=True)
        SignalManager.__init__(self)
        EventHelper.__init__(self)

        self._scope_initialized = False
        self._results_iterator: Iterator[Message] | None = None
        self._result_pattern: re.Pattern[str] | None = None
        self._show_result_chat_name = True

        self._search_params_changed = True
        self._last_search_string = ""

        self._ui = get_builder("search_view.ui", widgets=["search_box"])
        self._ui.results_listbox.set_header_func(self._header_func)
        self._ui.results_listbox.set_adjustment(
            self._ui.results_scrolled.get_vadjustment()
        )
        self._use_query = Gtk.ToggleButton(
            active=True,
            icon_name="lucide-text-cursor-input-symbolic",
            tooltip_text=_("Switch between search query and any text."),
            valign=Gtk.Align.CENTER,
            css_classes=["flat", "search-use-query"],
        )
        self._use_query.update_property(
            [Gtk.AccessibleProperty.LABEL], [_("Use search query")]
        )
        self._ui.query_entry_box.append(self._use_query)
        self._whole_word = Gtk.ToggleButton()
        self._match_case = Gtk.ToggleButton()
        self._highlight = Gtk.ToggleButton()
        self._setup_query_options()

        self._contact_filter = SearchContactFilter()
        self._connect(self._contact_filter, "contact-changed", self._on_contact_changed)
        self._ui.contact_box.append(self._contact_filter)
        self._setup_search_layout()
        self._setup_reset_button()
        self._pop_out_button = self._add_action_button(
            "lucide-square-arrow-up-right-exit-symbolic",
            _("Open in Window"),
            self._on_pop_out_clicked,
        )
        self._close_button = self._add_action_button(
            "lucide-x-symbolic", _("Close"), self._on_hide_clicked
        )

        self._search_filters = SearchFilters()
        self._connect(
            self._search_filters, "filter-changed", self._on_search_filters_changed
        )
        self._ui.search_box.insert_child_after(
            self._search_filters, self._ui.search_header
        )

        self.register_events(
            [
                ("account-enabled", ged.GUI1, self._on_account_state),
                ("account-disabled", ged.GUI1, self._on_account_state),
            ]
        )

        self._connect(self._use_query, "toggled", self._on_use_query_toggled)
        self._connect(self._ui.search_button, "clicked", self._on_search_requested)
        self._connect(self._ui.search_entry, "changed", self._on_search_entry_changed)
        self._connect(self._ui.search_entry, "activate", self._on_search_requested)
        self._connect(self._ui.results_scrolled, "edge-reached", self._on_edge_reached)
        self._connect(self._ui.results_listbox, "row-activated", self._on_row_activated)

        manager = app.app.get_shortcut_manager()
        (controller,) = manager.install_shortcuts(self, "search")
        press_guard = ShortcutPressGuard(controller)
        actions = Gio.SimpleActionGroup()
        for name, callback in (
            ("toggle-highlight", press_guard.once_per_press(self._toggle_highlight)),
            ("reset", self._confirm_reset_search),
        ):
            action = Gio.SimpleAction.new(name, None)
            self._connect(action, "activate", callback)
            actions.add_action(action)
        self.insert_action_group("search", actions)

    def _setup_reset_button(self) -> None:
        shortcuts = app.app.get_shortcut_manager().get_group("search")
        shortcut = shortcuts.get_for_action("search.reset")
        button = self._add_action_button(
            "lucide-rotate-ccw-symbolic", shortcut.label, self._confirm_reset_search
        )
        button.set_focus_on_click(False)
        shortcut.bind_tooltip(button)

    def _setup_query_options(self) -> None:
        shortcuts = app.app.get_shortcut_manager().get_group("search")
        shortcut = shortcuts.get_for_action("search.toggle-highlight")
        shortcut_label = Adw.ShortcutLabel(
            valign=Gtk.Align.CENTER, css_classes=["shortcut-label-small"]
        )

        shortcut.bind_shortcut_label(shortcut_label, hide_when_disabled=True)

        rows = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        for toggle, icon, label in (
            (self._whole_word, "lucide-whole-word-symbolic", _("Whole Word")),
            (self._match_case, "lucide-case-sensitive-symbolic", _("Match Case")),
            (self._highlight, "lucide-highlighter-symbolic", _("Highlight")),
        ):
            row = Gtk.Box(spacing=8)
            row.append(Gtk.Image(icon_name=icon))
            row.append(Gtk.Label(label=label, xalign=0, hexpand=True))
            if toggle is self._highlight:
                row.append(shortcut_label)
            toggle.set_child(row)
            toggle.add_css_class("flat")
            toggle.update_property([Gtk.AccessibleProperty.LABEL], [label])
            rows.append(toggle)
            self._connect(toggle, "toggled", self._on_query_option_toggled)

        menu = Gtk.MenuButton(
            icon_name="lucide-settings-2-symbolic",
            tooltip_text=_("Search Options"),
            popover=Gtk.Popover(child=rows),
            valign=Gtk.Align.CENTER,
            margin_end=4,
            css_classes=["flat", "search-query-options"],
        )
        menu.update_property([Gtk.AccessibleProperty.LABEL], [_("Search Options")])
        self._ui.query_entry_box.append(menu)
        self._ui.search_entry.bind_property(
            "sensitive", menu, "sensitive", GObject.BindingFlags.SYNC_CREATE
        )
        self._query_options_menu = menu

    def _add_action_button(
        self, icon_name: str, tooltip: str, callback: Callable[[Gtk.Button], None]
    ) -> Gtk.Button:
        button = Gtk.Button(
            child=Gtk.Image(icon_name=icon_name), tooltip_text=tooltip, focusable=True
        )
        self._ui.search_actions.append(button)
        self._connect(button, "clicked", callback)
        return button

    def _setup_search_layout(self) -> None:
        layout = self._ui.search_header.get_layout_manager()
        assert isinstance(layout, Gtk.GridLayout)
        query = layout.get_layout_child(self._ui.query_box)
        actions = layout.get_layout_child(self._ui.search_actions)

        condition = Adw.BreakpointCondition.parse("max-width: 500sp")
        assert condition is not None
        compact_breakpoint = Adw.Breakpoint.new(condition)
        for widget, prop, value in (
            (query, "row", 1),
            (query, "column", 0),
            (query, "column-span", 2),
            (actions, "column", 1),
            (self._ui.search_header, "column-spacing", 6),
            (self._ui.query_box, "margin-start", 0),
            (self._ui.query_box, "margin-end", 0),
        ):
            compact_breakpoint.add_setter(
                widget, prop, GObject.Value(GObject.TYPE_INT, value)
            )

        breakpoint_bin = Adw.BreakpointBin(
            child=self._ui.search_box,
            hexpand=True,
            width_request=300,
            height_request=320,
        )
        breakpoint_bin.add_breakpoint(compact_breakpoint)
        self.append(Adw.ToastOverlay(child=breakpoint_bin, hexpand=True, vexpand=True))

    def run_destroy(self) -> None:
        self._disconnect_all()
        self.unregister_events()
        self._remove_results()
        self._contact_filter.run_destroy()
        self._search_filters.run_destroy()
        app.check_finalize(self)

    def set_popped_out(self, popped_out: bool) -> None:
        self._pop_out_button.set_visible(not popped_out)
        self._close_button.set_visible(not popped_out)

    def _on_account_state(self, event: AccountEnabled | AccountDisabled) -> None:
        self._contact_filter.select(*self._contact_filter.get_contact())
        if isinstance(event, AccountDisabled):
            self._stop_search()
            results = self._ui.results_listbox
            rows = list(iterate_listbox_children(results))
            for row in rows:
                assert isinstance(row, ResultRow)
                if row.account == event.account:
                    row.run_destroy()
                    results.remove(row)
            if rows and results.get_row_at_index(0) is None:
                self._set_placeholder_mode(PlaceholderMode.NO_RESULTS)
        self._search_state_changed()

    def _header_func(self, row: ResultRow, before: ResultRow | None) -> None:
        if (
            before is None
            or before.remote_jid != row.remote_jid
            or before.local_timestamp.date() != row.local_timestamp.date()
        ):
            row.set_header(
                RowHeader(
                    row.account,
                    row.remote_jid,
                    row.local_timestamp,
                    show_name=self._show_result_chat_name,
                )
            )
        else:
            row.set_header(None)

    def _toggle_highlight(
        self, _action: Gio.SimpleAction, _param: GLib.Variant | None
    ) -> None:
        self._highlight.set_active(not self._highlight.get_active())

    def _confirm_reset_search(self, *_args: object) -> None:
        parent = self.get_root()
        if not isinstance(parent, Gtk.Window):
            return

        ConfirmationAlertDialog(
            _("Reset Search?"),
            _("This will clear the current query, filters, and results."),
            _("_Reset"),
            appearance="destructive",
            callback=self._reset_search,
            parent=parent,
        )

    def _reset_search(self) -> None:
        self._select_current_chat()
        self._last_search_string = ""
        self._ui.search_entry.set_text("")
        for button in (self._whole_word, self._match_case, self._highlight):
            button.set_active(False)
        self._use_query.set_active(True)
        self._search_filters.reset()
        self._set_missing_query(False)
        self._clear_results()

    def _on_hide_clicked(self, _button: Gtk.Button) -> None:
        self.emit("hide-search")

    def _on_pop_out_clicked(self, _button: Gtk.Button) -> None:
        self.emit("pop-out")

    def _clear_results(self) -> None:
        self._remove_results()
        self._result_pattern = None

        self._ui.results_listbox.set_placeholder(self._ui.status_page)
        self._ui.results_listbox.set_header_func(self._header_func)
        self._ui.results_scrolled.get_vadjustment().set_value(0)
        self._set_placeholder_mode(PlaceholderMode.INITIAL)

    def _stop_search(self) -> None:
        iterator = self._results_iterator
        self._results_iterator = None
        if isinstance(iterator, Generator):
            iterator.close()

    def _remove_results(self) -> None:
        self._stop_search()

        self._ui.results_listbox.set_header_func(None)
        for row in iterate_listbox_children(self._ui.results_listbox):
            assert isinstance(row, ResultRow)
            row.run_destroy()
        self._ui.results_listbox.remove_all()

    def _search_state_changed(self) -> None:
        self._search_params_changed = True
        self._ui.search_button.set_sensitive(True)

    def _on_contact_changed(
        self, contact_filter: SearchContactFilter, refresh_results: bool
    ) -> None:
        self._search_filters.set_contact(
            *contact_filter.get_contact(), refresh_results=refresh_results
        )

    def _on_use_query_toggled(self, toggle: Gtk.ToggleButton) -> None:
        use_query = toggle.get_active()
        entry = self._ui.search_entry
        entry.set_sensitive(use_query)
        entry.set_text(self._last_search_string if use_query else "")
        entry.set_placeholder_text(_("Search…") if use_query else _("Searching all…"))
        self._update_search_state(refresh_results=True)

    def _on_search_filters_changed(
        self, _search_filters: SearchFilters, refresh_results: bool
    ) -> None:
        self._update_search_state(refresh_results=refresh_results)

    def _update_search_state(self, *, refresh_results: bool) -> None:
        can_search = not self._use_query.get_active() or bool(
            self._ui.search_entry.get_text()
        )
        self._set_missing_query(not can_search)
        self._search_state_changed()

        if refresh_results:
            if can_search:
                self._search()
            else:
                self._clear_results()

    def _on_search_entry_changed(self, entry: Gtk.SearchEntry) -> None:
        if self._use_query.get_active():
            self._last_search_string = entry.get_text()
        self._set_missing_query(False)
        self._search_state_changed()

    def _on_search_requested(self, _widget: Gtk.Widget) -> None:
        self._search()

    def _on_query_option_toggled(self, toggle: Gtk.ToggleButton) -> None:
        if any(
            option.get_active()
            for option in (self._whole_word, self._match_case, self._highlight)
        ):
            self._query_options_menu.add_css_class("options-active")
        else:
            self._query_options_menu.remove_css_class("options-active")

        if toggle is self._highlight:
            pattern = self._result_pattern if toggle.get_active() else None
            for row in iterate_listbox_children(self._ui.results_listbox):
                assert isinstance(row, ResultRow)
                row.set_highlight(pattern)
            return

        if self._ui.search_entry.get_text() and self._use_query.get_active():
            self._search_state_changed()
            self._search()

    def _set_missing_query(self, missing: bool) -> None:
        box = self._ui.query_entry_box
        if missing:
            box.add_css_class(CSS_CLASS_FIELD_MISSING)
        else:
            box.remove_css_class(CSS_CLASS_FIELD_MISSING)

    def _search(self) -> None:
        if not self._search_params_changed:
            return

        use_query = self._use_query.get_active()
        text = self._ui.search_entry.get_text() if use_query else ""
        if use_query and not text:
            self._set_missing_query(True)
            return

        search_filter = self._search_filters.get_filters()
        self._search_params_changed = False
        self._ui.search_button.set_sensitive(False)
        self._clear_results()

        pattern = self._get_query_pattern(text) if text else None
        self._result_pattern = pattern
        account, jid = self._contact_filter.get_contact()
        self._show_result_chat_name = jid is None
        self._set_placeholder_mode(PlaceholderMode.SEARCHING)
        self._results_iterator = app.storage.archive.search_archive(
            account,
            jid,
            text,
            from_users=search_filter.usernames,
            before=search_filter.before,
            after=search_filter.after,
            direction=search_filter.direction,
            from_jids=search_filter.jids,
            pattern=pattern.pattern if pattern is not None else None,
        )
        self._add_results()

    def _get_query_pattern(self, text: str) -> re.Pattern[str]:
        pattern = re.escape(text)
        if self._whole_word.get_active():
            pattern = rf"(?<!\w){pattern}(?!\w)"
        if not self._match_case.get_active():
            pattern = f"(?i){pattern}"
        return re.compile(pattern)

    def _set_placeholder_mode(self, placeholder_mode: PlaceholderMode) -> None:
        if placeholder_mode == PlaceholderMode.SEARCHING:
            self._ui.status_page.set_title(_("Searching…"))
            self._ui.status_page.set_description(None)
            self._ui.status_page.set_paintable(
                Adw.SpinnerPaintable(widget=self._ui.status_page)
            )
            return

        if placeholder_mode == PlaceholderMode.NO_RESULTS:
            text = _("No Results Found")
            description = _("Try a different search")
        else:
            # PlaceholderMode.INITIAL
            text = _("Search")
            description = _("Search in chats…")

        self._ui.status_page.set_icon_name("lucide-search-symbolic")
        self._ui.status_page.set_title(text)
        self._ui.status_page.set_description(description)

    def _add_results(self) -> None:
        assert self._results_iterator is not None
        has_results = False
        highlight = self._result_pattern if self._highlight.get_active() else None
        for message in itertools.islice(self._results_iterator, 25):
            # With the current database design for corrections, we found
            # no way of only searching within the last correction of a
            # message so the search can return the original message, the
            # last correction or any in between correction.

            if message.get_last_correction() is not None:
                # This is only true for original messages which have
                # corrections, dont show them because they are obsolete
                continue

            if message.correction_id:
                # This is only true for the correction of a message.
                # We need to find out if this correction is obsolete by
                # checking if this correction is the last correction

                original_message = app.storage.archive.get_corrected_message(message)
                if original_message is None:
                    continue

                last_correction = original_message.get_last_correction()
                assert last_correction is not None
                if message.pk != last_correction.pk:
                    # This was a search hit on a correction which is not
                    # the last correction available, so ignore it
                    continue

            result_row = ResultRow(message, highlight)
            self._ui.results_listbox.append(result_row)
            has_results = True

        if not has_results:
            self._set_placeholder_mode(PlaceholderMode.NO_RESULTS)

    def _on_edge_reached(
        self, _scrolledwin: Gtk.ScrolledWindow, pos: Gtk.PositionType
    ) -> None:
        if pos != Gtk.PositionType.BOTTOM or self._results_iterator is None:
            return

        self._add_results()

    def _on_row_activated(self, _listbox: Gtk.ListBox, row: ResultRow) -> None:
        app.window.scroll_to_message(row.account, row.message)

    def set_focus(self) -> None:
        if not self._scope_initialized:
            self._scope_initialized = True
            self._select_current_chat()
        self._ui.search_entry.grab_focus()

    def _select_current_chat(self) -> None:
        contact = app.window.get_control().get_contact()
        if contact is None:
            self._contact_filter.select(None, None)
        else:
            self._contact_filter.select(contact.account, contact.jid)


class RowHeader(Gtk.Box):
    def __init__(
        self, account: str, jid: JID, local_timestamp: dt.datetime, *, show_name: bool
    ) -> None:
        Gtk.Box.__init__(self, hexpand=True)

        format_string = app.settings.get("time_format")
        if local_timestamp.date() <= dt.datetime.today().date():
            format_string = "%a " + app.settings.get("date_format")
        header = Gtk.CenterBox(
            hexpand=True,
            css_classes=["search-view-header"],
        )
        if show_name:
            client = app.get_client(account)
            contact = client.get_module("Contacts").get_contact(jid)
            assert isinstance(
                contact, BareContact | GroupchatContact | GroupchatParticipant
            )
            name = Gtk.Label(
                label=contact.name or "",
                ellipsize=Pango.EllipsizeMode.END,
                max_width_chars=80,
                xalign=0,
                margin_end=6,
                css_classes=["search-view-header-contact"],
            )
            header.set_start_widget(name)
        header.set_end_widget(Gtk.Label(label=local_timestamp.strftime(format_string)))
        self.append(header)


class ResultRow(Gtk.ListBoxRow, SignalManager):
    def __init__(self, message: Message, highlight: re.Pattern[str] | None) -> None:
        Gtk.ListBoxRow.__init__(self)
        SignalManager.__init__(self)

        self._context_menu: Gtk.Popover | None = None
        self._quote_button: Gtk.Button | None = None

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

        self.add_css_class("card")
        self.add_css_class("search-view-row")
        self.add_css_class("opacity-0")

        contact_name = self.contact.name
        if is_groupchat:
            contact_name = message.resource or self.remote_jid.localpart
            assert contact_name is not None

        avatar = Gtk.Image(
            paintable=self._get_avatar(direction, contact_name),
            pixel_size=AvatarSize.ROSTER,
            valign=Gtk.Align.START,
        )
        time_label = Gtk.Label(
            label=self.local_timestamp.strftime(app.settings.get("time_format")),
            halign=Gtk.Align.END,
            single_line_mode=True,
            css_classes=["dimmed"],
        )
        name_label = Gtk.Label(
            label=contact_name,
            halign=Gtk.Align.START,
            ellipsize=Pango.EllipsizeMode.END,
            single_line_mode=True,
            css_classes=["bold"],
        )

        text = message.text
        assert text is not None

        self._message_widget = MessageWidget(
            self.account, selectable=False, highlight=highlight
        )
        self._message_widget.add_with_styling(text, nickname=contact_name)

        grid = Gtk.Grid(
            row_spacing=3, column_spacing=12, css_classes=["search-view-row-grid"]
        )
        grid.attach(avatar, 0, 0, 1, 2)
        grid.attach(time_label, 2, 0, 1, 1)
        grid.attach(name_label, 1, 0, 1, 1)
        grid.attach(self._message_widget, 1, 1, 2, 1)
        self.set_child(grid)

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
        assert self._quote_button is not None
        self._quote_button.set_sensitive(app.window.get_control().has_active_chat())
        gesture.set_state(Gtk.EventSequenceState.CLAIMED)
        self._context_menu.set_pointing_to(GdkRectangle(x=int(x), y=int(y)))
        self._context_menu.popup()

    def _create_context_menu(self, text: str) -> None:
        contents = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)

        def add_button(
            label: str, icon: str, callback: Callable[[Gtk.Button, str], None]
        ) -> Gtk.Button:
            row = Gtk.Box(spacing=8)
            row.append(Gtk.Image(icon_name=icon))
            row.append(Gtk.Label(label=label, xalign=0))
            button = Gtk.Button(child=row, css_classes=["flat"])
            self._connect(button, "clicked", callback, text)
            contents.append(button)
            return button

        add_button(_("Copy message"), "lucide-copy-symbolic", self._copy_message)
        self._quote_button = add_button(
            _("Quote message"),
            "lucide-message-square-quote-symbolic",
            self._quote_message,
        )
        self._context_menu = Gtk.Popover(child=contents, has_arrow=False)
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
            self._quote_button = None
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


@dataclass
class SearchFilterData:
    usernames: list[str] | None
    jids: set[JID]
    before: dt.datetime | None
    after: dt.datetime | None
    direction: ChatDirection | None


class DateFilter(Enum):
    DATE = auto()
    BEFORE = auto()
    AFTER = auto()


class FromFilter(Enum):
    USER = auto()
    RECEIVED = auto()
    SENT = auto()


def _set_pill_selected(
    pill: Gtk.Button, icon: Gtk.Image | None, selected: bool
) -> None:
    if selected:
        pill.set_state_flags(Gtk.StateFlags.CHECKED, False)
    else:
        pill.unset_state_flags(Gtk.StateFlags.CHECKED)
    if icon is not None:
        icon.set_from_icon_name(
            "lucide-check-symbolic" if selected else "lucide-plus-symbolic"
        )


@dataclass
class DateFilterRow:
    row: Gtk.Box
    pill: Gtk.Button
    pill_icon: Gtk.Image
    value_label: Gtk.Label
    picker: Gtk.MenuButton
    calendar: Gtk.Calendar
    previous_day_button: Gtk.Button
    next_day_button: Gtk.Button
    range_error: Gtk.Label
    day_selected_handler: int
    date: dt.datetime | None = None

    def select_date(self, date: GLib.DateTime) -> None:
        self.date = dt.datetime(*date.get_ymd(), tzinfo=dt.UTC)
        date_format = app.settings.get("date_format")
        self.value_label.set_text(self.date.strftime(date_format))
        _set_pill_selected(self.pill, self.pill_icon, True)
        self.pill.set_sensitive(False)

    def clear(self) -> None:
        self.row.set_visible(False)
        self.picker.popdown()
        self.date = None
        self.value_label.set_text("—")
        _set_pill_selected(self.pill, self.pill_icon, False)
        self.pill.set_sensitive(True)


class SearchFilters(Gtk.Expander, SignalManager):
    __gsignals__ = {
        "filter-changed": (GObject.SignalFlags.RUN_LAST, None, (bool,)),
    }

    def __init__(self) -> None:
        Gtk.Expander.__init__(
            self, label=_("Search Filters"), width_request=260, margin_top=6
        )
        SignalManager.__init__(self)

        self._from_filter: FromFilter | None = None
        self._account: str | None = None
        self._jid: JID | None = None
        self._selected_users: set[ContactIdentity] = set()
        self._user_window: SearchUserFilterWindow | None = None

        self._ui = get_builder("search_view.ui", widgets=["search_filter_groups"])
        self.set_child(self._ui.search_filter_groups)
        self._selected_user_items = Gio.ListStore(item_type=SearchUserListItem)
        self._selected_users_view = SearchUserListView(
            self._selected_user_items, self._on_user_removed
        )
        self._ui.selected_users_scrolled.set_child(self._selected_users_view)
        self._connect(
            self._selected_user_items, "items-changed", self._on_selected_users_changed
        )
        self._filter_heading_column = Gtk.SizeGroup(mode=Gtk.SizeGroupMode.HORIZONTAL)
        self._filter_line_height = Gtk.SizeGroup(mode=Gtk.SizeGroupMode.VERTICAL)
        when_heading = Gtk.Label(label=_("When:"), xalign=1)
        self._filter_heading_column.add_widget(when_heading)
        self._when_group = self._add_filter_group(when_heading)
        from_group = self._add_filter_group(Gtk.Label(label=_("From:"), xalign=0))
        self._date_range_labels = Gtk.SizeGroup(mode=Gtk.SizeGroupMode.HORIZONTAL)
        self._date_range_values = Gtk.SizeGroup(mode=Gtk.SizeGroupMode.HORIZONTAL)
        self._date_filters: dict[DateFilter, DateFilterRow] = {}
        previous_row: Gtk.Widget | None = None
        for kind, label, row_label in (
            (DateFilter.DATE, _("Date"), _("Date:")),
            (DateFilter.AFTER, _("After"), _("After:")),
            (DateFilter.BEFORE, _("Before"), _("Before:")),
        ):
            date_filter = self._add_date_filter(kind, label, row_label)
            self._date_filters[kind] = date_filter
            self._ui.active_filter_rows.insert_child_after(
                date_filter.row, previous_row
            )
            previous_row = date_filter.row

        for row in iterate_children(self._ui.active_filter_rows):
            self._connect(
                row, "notify::visible", self._on_filter_row_visibility_changed
            )

        self._from_pills: dict[FromFilter, tuple[Gtk.Button, Gtk.Image | None]] = {}
        for kind, label in (
            (FromFilter.USER, _("User")),
            (FromFilter.RECEIVED, _("Received")),
            (FromFilter.SENT, _("Sent")),
        ):
            pill = Gtk.Button()
            icon = self._add_filter_pill(from_group, pill, label)
            self._from_pills[kind] = (pill, None if kind == FromFilter.USER else icon)
            self._connect(pill, "clicked", self._on_from_pill_clicked, kind)

    def _add_filter_group(self, heading: Gtk.Label) -> Gtk.Box:
        group = Gtk.Box(spacing=6)
        heading.set_valign(Gtk.Align.START)
        self._filter_line_height.add_widget(heading)
        group.append(heading)
        self._ui.filter_sections.append(group)
        return group

    def _add_filter_pill(
        self,
        group: Gtk.Box,
        pill: Gtk.Button,
        label: str,
        icon_name: str = "lucide-plus-symbolic",
    ) -> Gtk.Image:
        icon = Gtk.Image(icon_name=icon_name)
        content = Gtk.Box(spacing=6)
        content.append(Gtk.Label(label=label, ellipsize=Pango.EllipsizeMode.END))
        content.append(icon)
        pill.set_child(content)
        pill.add_css_class("pill")
        pill.add_css_class("search-filter-pill")
        self._filter_line_height.add_widget(pill)
        group.append(pill)
        return icon

    def _on_filter_row_visibility_changed(
        self, _row: Gtk.Widget, _param: GObject.ParamSpec
    ) -> None:
        rows = self._ui.active_filter_rows
        rows.set_visible(any(row.get_visible() for row in iterate_children(rows)))

    def _add_date_filter(
        self, kind: DateFilter, label: str, row_label: str
    ) -> DateFilterRow:
        pill = Gtk.Button()
        icon = self._add_filter_pill(self._when_group, pill, label)

        calendar = Gtk.Calendar()
        calendar.add_css_class("p-6")
        if kind != DateFilter.DATE:
            calendar.add_css_class("search-range-calendar")
        range_error = Gtk.Label(
            label=_("The After date must be on or before the Before date."),
            wrap=True,
            max_width_chars=30,
            visible=False,
        )
        range_error.add_css_class("error")
        range_error.add_css_class("p-6")
        calendar_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        calendar_box.append(calendar)
        calendar_box.append(range_error)
        popover = Gtk.Popover(child=calendar_box)
        picker = Gtk.MenuButton(
            icon_name="lucide-calendar-symbolic",
            tooltip_text=_("Set date…"),
            popover=popover,
        )
        remove_button = Gtk.Button(
            icon_name="lucide-minus-symbolic", tooltip_text=_("Remove Filter")
        )
        remove_box = Gtk.Box()
        remove_box.append(remove_button)
        self._filter_heading_column.add_widget(remove_box)

        value_label = Gtk.Label(label="—", xalign=0, ellipsize=Pango.EllipsizeMode.END)
        filter_label = Gtk.Label(label=row_label, xalign=0)
        if kind != DateFilter.DATE:
            self._date_range_labels.add_widget(filter_label)
            self._date_range_values.add_widget(value_label)

        row = Gtk.Box(spacing=6, visible=False)
        row.append(remove_box)
        row.append(filter_label)
        row.append(value_label)

        previous_day = Gtk.Button(
            icon_name="lucide-chevron-left-symbolic",
            tooltip_text=_("Previous Day"),
            sensitive=False,
        )
        next_day = Gtk.Button(
            icon_name="lucide-chevron-right-symbolic",
            tooltip_text=_("Next Day"),
            sensitive=False,
        )
        date_controls = Gtk.Box()
        date_controls.add_css_class("linked")
        date_controls.append(previous_day)
        date_controls.append(picker)
        date_controls.append(next_day)
        row.append(date_controls)

        self._connect(previous_day, "clicked", self._on_shift_date, kind, -1)
        self._connect(next_day, "clicked", self._on_shift_date, kind, 1)
        self._connect(pill, "clicked", self._on_date_pill_clicked, kind)
        day_selected_handler = self._connect(
            calendar, "day-selected", self._on_date_selected, kind
        )
        for signal in ("map", "notify::month", "notify::year"):
            self._connect(calendar, signal, self._update_date_marks)
            if kind != DateFilter.DATE:
                self._connect(calendar, signal, self._update_date_range)
        self._connect(popover, "closed", self._on_date_picker_closed, kind)
        self._connect(remove_button, "clicked", self._on_date_filter_removed, kind)
        return DateFilterRow(
            row,
            pill,
            icon,
            value_label,
            picker,
            calendar,
            previous_day,
            next_day,
            range_error,
            day_selected_handler,
        )

    def run_destroy(self) -> None:
        if self._user_window is not None:
            self._user_window.close()
        self._selected_users.clear()
        self._selected_users_view.run_destroy()
        self._selected_user_items.remove_all()
        self._ui.selected_users_scrolled.set_child(None)
        self._disconnect_all()
        app.check_finalize(self)

    def _on_from_pill_clicked(self, _pill: Gtk.Button, kind: FromFilter) -> None:
        if kind == FromFilter.USER:
            if self._user_window is None:
                parent = self.get_root()
                if not isinstance(parent, Gtk.Window):
                    return
                self._user_window = SearchUserFilterWindow(
                    get_search_identities(self._account, self._jid),
                    self._selected_users,
                    self._on_user_window_closed,
                    parent,
                )
            self._user_window.present()
            return

        if kind == FromFilter.SENT and self._from_filter == FromFilter.USER:
            parent = self.get_root()
            if not isinstance(parent, Gtk.Window):
                return

            ConfirmationAlertDialog(
                _("Replace User Filter?"),
                _("Selecting Sent will clear your selected users."),
                _("_Replace"),
                appearance="destructive",
                callback=self._on_replace_users_confirmed,
                parent=parent,
            )
            return

        selected = None if self._from_filter == kind else kind
        self._set_from_filter(selected, refresh_results=True)

    def _on_replace_users_confirmed(self) -> None:
        if self._from_filter == FromFilter.USER:
            self._set_from_filter(FromFilter.SENT, refresh_results=True)

    def _on_user_window_closed(self, selected: set[ContactIdentity] | None) -> None:
        self._user_window = None
        if selected is None or (not selected and self._from_filter != FromFilter.USER):
            return

        self._selected_users = selected
        self._set_from_filter(
            FromFilter.USER if selected else None, refresh_results=True
        )

    def _on_user_removed(self, user: ContactIdentity) -> None:
        self._selected_users.remove(user)
        if not self._selected_users:
            self._set_from_filter(None, refresh_results=True)
            self._from_pills[FromFilter.USER][0].grab_focus()
            return

        for index, item in enumerate(self._selected_user_items):
            if item.user == user:
                self._selected_user_items.remove(index)
                break
        self._update_state(refresh_results=True)

    def _show_selected_users(self) -> None:
        users = sorted(self._selected_users, key=ContactIdentity.sort_key)
        self._selected_user_items.splice(
            0,
            self._selected_user_items.get_n_items(),
            [SearchUserListItem(user) for user in users],
        )

    def _on_selected_users_changed(self, model: Gio.ListModel, *_args: int) -> None:
        count = model.get_n_items()
        scrolled = self._ui.selected_users_scrolled
        scrolled.set_policy(
            Gtk.PolicyType.NEVER,
            Gtk.PolicyType.AUTOMATIC if count > 1 else Gtk.PolicyType.NEVER,
        )
        scrolled.set_visible(count > 0)

    def _set_from_filter(
        self, kind: FromFilter | None, *, refresh_results: bool = False
    ) -> None:
        self._from_filter = kind
        for pill_kind, (pill, icon) in self._from_pills.items():
            _set_pill_selected(pill, icon, pill_kind == kind)

        if kind != FromFilter.USER:
            if self._user_window is not None:
                self._user_window.close()
            self._selected_users.clear()
        self._show_selected_users()

        self._update_state(refresh_results=refresh_results)

    def _on_date_pill_clicked(self, _pill: Gtk.Button, kind: DateFilter) -> None:
        conflicts = (
            (DateFilter.BEFORE, DateFilter.AFTER)
            if kind == DateFilter.DATE
            else (DateFilter.DATE,)
        )
        if any(self._date_filters[conflict].date is not None for conflict in conflicts):
            parent = self.get_root()
            if not isinstance(parent, Gtk.Window):
                return

            ConfirmationAlertDialog(
                _("Replace Date Filters?"),
                _(
                    "The current date filters will be cleared before opening the calendar."
                ),
                _("_Replace"),
                appearance="destructive",
                callback=lambda: self._open_date_filter(kind, conflicts),
                parent=parent,
            )
            return

        self._open_date_filter(kind, conflicts)

    def _open_date_filter(
        self, kind: DateFilter, conflicts: tuple[DateFilter, ...]
    ) -> None:
        selection_changed = False
        for conflict in conflicts:
            date_filter = self._date_filters[conflict]
            selection_changed = selection_changed or date_filter.date is not None
            date_filter.clear()

        date_filter = self._date_filters[kind]
        if not date_filter.row.get_visible():
            today = GLib.DateTime.new_now_local()
            assert today is not None
            date_filter.calendar.select_day(today)
            date_filter.row.set_visible(True)
            if kind == DateFilter.DATE:
                date_filter.select_date(today)
                selection_changed = True
        date_filter.picker.popup()

        if selection_changed:
            self._update_state(refresh_results=True)

    def _on_date_selected(self, calendar: Gtk.Calendar, kind: DateFilter) -> None:
        date_filter = self._date_filters[kind]
        if not date_filter.row.get_visible():
            return

        date = calendar.get_date()
        day = dt.date(*date.get_ymd())
        if self._clamp_date_to_range(kind, day) != day:
            if date_filter.date is not None:
                with calendar.handler_block(date_filter.day_selected_handler):
                    calendar.select_day(convert_py_to_glib_datetime(date_filter.date))
            date_filter.range_error.set_visible(True)
            return

        date_filter.select_date(date)
        date_filter.picker.popdown()

        self._update_state(refresh_results=True)

    def _update_date_marks(self, calendar: Gtk.Calendar, *_args: object) -> None:
        if not calendar.get_mapped():
            return

        calendar.clear_marks()
        year, month, _day = calendar.get_date().get_ymd()
        for day in app.storage.archive.get_days_containing_messages(
            self._account, self._jid, year, month
        ):
            calendar.mark_day(day)

    def _update_date_range(self, calendar: Gtk.Calendar, *_args: object) -> None:
        if not calendar.get_mapped():
            return

        after = self._date_filters[DateFilter.AFTER].date
        before = self._date_filters[DateFilter.BEFORE].date
        start = after.date() if after is not None else None
        end = before.date() if before is not None else None
        year, month, _day = calendar.get_date().get_ymd()
        for cell, _parent in iterate_widget_tree(calendar, only_children=True):
            if not isinstance(cell, Gtk.Label) or not cell.has_css_class("day-number"):
                continue

            cell.remove_css_class("search-date-range")
            cell.remove_css_class("search-date-bound")
            text = cell.get_text()
            if cell.has_css_class("other-month") or not text.isdecimal():
                continue

            day = dt.date(year, month, int(text))
            if day in (start, end):
                cell.add_css_class("search-date-bound")
            elif (start is not None or end is not None) and (
                (start is None or day > start) and (end is None or day < end)
            ):
                cell.add_css_class("search-date-range")

    def _on_shift_date(self, button: Gtk.Button, kind: DateFilter, offset: int) -> None:
        date_filter = self._date_filters[kind]
        if date_filter.date is None or not button.get_sensitive():
            return

        day = date_filter.date.date() + dt.timedelta(days=offset)
        date_filter.calendar.select_day(convert_py_to_glib_datetime(day))

    def _clamp_date_to_range(self, kind: DateFilter, day: dt.date) -> dt.date:
        if kind == DateFilter.BEFORE:
            after = self._date_filters[DateFilter.AFTER].date
            if after is not None:
                return max(day, after.date())
        elif kind == DateFilter.AFTER:
            before = self._date_filters[DateFilter.BEFORE].date
            if before is not None:
                return min(day, before.date())
        return day

    def _update_date_navigation(self, has_date_filter: bool) -> None:
        first_day = None
        if has_date_filter:
            first_message = app.storage.archive.get_first_message_ts(
                self._account, self._jid
            )
            if first_message is not None:
                first_day = first_message.astimezone().date()

        today = dt.date.today()
        one_day = dt.timedelta(days=1)
        for kind, date_filter in self._date_filters.items():
            day = date_filter.date.date() if date_filter.date is not None else None
            date_filter.previous_day_button.set_sensitive(
                day is not None
                and first_day is not None
                and day > first_day
                and self._clamp_date_to_range(kind, day - one_day) == day - one_day
            )
            date_filter.next_day_button.set_sensitive(
                day is not None
                and day < today
                and self._clamp_date_to_range(kind, day + one_day) == day + one_day
            )

    def _on_date_picker_closed(self, _popover: Gtk.Popover, kind: DateFilter) -> None:
        date_filter = self._date_filters[kind]
        date_filter.range_error.set_visible(False)
        if date_filter.date is None and date_filter.row.get_visible():
            date_filter.clear()

    def _on_date_filter_removed(self, _button: Gtk.Button, kind: DateFilter) -> None:
        date_filter = self._date_filters[kind]
        had_selection = date_filter.date is not None
        date_filter.clear()
        date_filter.pill.grab_focus()
        if had_selection:
            self._update_state(refresh_results=True)

    def _update_state(self, *, refresh_results: bool = False) -> None:
        has_date_filter = any(
            item.date is not None for item in self._date_filters.values()
        )
        self._update_date_navigation(has_date_filter)
        for kind in (DateFilter.AFTER, DateFilter.BEFORE):
            self._update_date_range(self._date_filters[kind].calendar)
        if self._from_filter is not None or has_date_filter:
            self.set_label(_("Search Filters (Active)"))
        else:
            self.set_label(_("Search Filters"))

        self.emit("filter-changed", refresh_results)

    def reset(self) -> None:
        for date_filter in self._date_filters.values():
            date_filter.clear()
        self._set_from_filter(None)

    def set_contact(
        self, account: str | None, jid: JID | None, *, refresh_results: bool = False
    ) -> None:
        self._account = account
        self._jid = jid
        for date_filter in self._date_filters.values():
            self._update_date_marks(date_filter.calendar)
        contact = None
        if account is not None and jid is not None:
            client = app.get_client(account)
            contact = client.get_module("Contacts").get_contact(jid)

        is_bare_contact = isinstance(contact, BareContact)
        user_pill = self._from_pills[FromFilter.USER][0]
        user_pill.set_visible(not is_bare_contact)
        self._set_from_filter(None, refresh_results=refresh_results)

    def get_filters(self) -> SearchFilterData:
        jids = {user.jid for user in self._selected_users if user.jid is not None}
        usernames = sorted(
            user.nick
            for user in self._selected_users
            if user.jid is None and user.nick is not None
        )
        direction = None
        if self._from_filter == FromFilter.SENT:
            direction = ChatDirection.OUTGOING
        elif self._from_filter == FromFilter.RECEIVED or self._selected_users:
            direction = ChatDirection.INCOMING

        exact_date = self._date_filters[DateFilter.DATE].date
        before = self._date_filters[DateFilter.BEFORE].date
        after = self._date_filters[DateFilter.AFTER].date
        if exact_date is not None:
            day = exact_date.date()
            after = dt.datetime.combine(day, dt.time.min).astimezone(dt.UTC)
            before = dt.datetime.combine(day, dt.time.max).astimezone(dt.UTC)

        return SearchFilterData(
            usernames=usernames or None,
            jids=jids,
            before=before,
            after=after,
            direction=direction,
        )
