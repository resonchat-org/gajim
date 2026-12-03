# SPDX-FileCopyrightText: Contributors to Gajim <https://gajim.org/>
#
# SPDX-License-Identifier: GPL-3.0-only

from __future__ import annotations

import itertools
import re
from collections.abc import Generator
from collections.abc import Iterator
from enum import IntEnum

from gi.repository import Adw
from gi.repository import Gio
from gi.repository import GLib
from gi.repository import GObject
from gi.repository import Gtk

from gajim.common import app
from gajim.common import ged
from gajim.common.events import AccountDisabled
from gajim.common.events import AccountEnabled
from gajim.common.ged import EventHelper
from gajim.common.i18n import _
from gajim.common.storage.archive.models import Message

from gajim.gtk.alert import ConfirmationAlertDialog
from gajim.gtk.search_contact_filter import SearchContactFilter
from gajim.gtk.search_filters import SearchFilters
from gajim.gtk.search_result_row import ResultRow
from gajim.gtk.search_result_row import RowHeader
from gajim.gtk.shortcut_manager import ShortcutPressGuard
from gajim.gtk.util.classes import SignalManager
from gajim.gtk.util.misc import get_ui_string
from gajim.gtk.util.misc import iterate_listbox_children

CSS_CLASS_FIELD_MISSING = "field-missing"


class PlaceholderMode(IntEnum):
    INITIAL = 0
    SEARCHING = 1
    NO_RESULTS = 2


@Gtk.Template(string=get_ui_string("search_view.ui"))
class SearchView(Gtk.Box, SignalManager, EventHelper):
    __gtype_name__ = "SearchView"

    __gsignals__ = {
        "hide-search": (GObject.SignalFlags.RUN_FIRST, None, ()),
        "pop-out": (GObject.SignalFlags.RUN_FIRST, None, ()),
    }

    _search_header: Gtk.Grid = Gtk.Template.Child()
    _query_box: Gtk.Box = Gtk.Template.Child()
    _query_entry_box: Gtk.Box = Gtk.Template.Child()
    _search_entry: Gtk.SearchEntry = Gtk.Template.Child()
    _search_button: Gtk.Button = Gtk.Template.Child()
    _search_actions: Gtk.Box = Gtk.Template.Child()
    _results_scrolled: Gtk.ScrolledWindow = Gtk.Template.Child()
    _results_listbox: Gtk.ListBox = Gtk.Template.Child()
    _status_page: Adw.StatusPage = Gtk.Template.Child()
    _compact_breakpoint: Adw.Breakpoint = Gtk.Template.Child()
    _use_query: Gtk.ToggleButton = Gtk.Template.Child()
    _whole_word: Gtk.ToggleButton = Gtk.Template.Child()
    _match_case: Gtk.ToggleButton = Gtk.Template.Child()
    _highlight: Gtk.ToggleButton = Gtk.Template.Child()
    _highlight_shortcut_label: Adw.ShortcutLabel = Gtk.Template.Child()
    _query_options_menu: Gtk.MenuButton = Gtk.Template.Child()
    _reset_button: Gtk.Button = Gtk.Template.Child()
    _pop_out_button: Gtk.Button = Gtk.Template.Child()
    _close_button: Gtk.Button = Gtk.Template.Child()
    _contact_filter: SearchContactFilter = Gtk.Template.Child()
    _search_filters: SearchFilters = Gtk.Template.Child()

    def __init__(self) -> None:
        Gtk.Box.__init__(self)
        SignalManager.__init__(self)
        EventHelper.__init__(self)

        self._scope_initialized = False
        self._results_iterator: Iterator[Message] | None = None
        self._result_pattern: re.Pattern[str] | None = None
        self._show_result_chat_name = True

        self._search_params_changed = True
        self._last_search_string = ""

        self._results_listbox.set_header_func(self._header_func)
        self._results_listbox.set_adjustment(self._results_scrolled.get_vadjustment())
        self._setup_search_layout()
        self._setup_query_options()

        self._connect(self._contact_filter, "contact-changed", self._on_contact_changed)
        self._connect(
            self._search_filters, "filter-changed", self._on_search_filters_changed
        )
        self._connect(self._reset_button, "clicked", self._confirm_reset_search)
        self._connect(self._pop_out_button, "clicked", self._on_pop_out_clicked)
        self._connect(self._close_button, "clicked", self._on_hide_clicked)

        self.register_events(
            [
                ("account-enabled", ged.GUI1, self._on_account_state),
                ("account-disabled", ged.GUI1, self._on_account_state),
            ]
        )

        self._connect(self._use_query, "toggled", self._on_use_query_toggled)
        self._connect(self._search_button, "clicked", self._on_search_requested)
        self._connect(self._search_entry, "changed", self._on_search_entry_changed)
        self._connect(self._search_entry, "activate", self._on_search_requested)
        self._connect(self._results_scrolled, "edge-reached", self._on_edge_reached)
        self._connect(self._results_listbox, "row-activated", self._on_row_activated)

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

    def _setup_query_options(self) -> None:
        shortcuts = app.app.get_shortcut_manager().get_group("search")
        shortcuts.get_for_action("search.reset").bind_tooltip(self._reset_button)
        shortcuts.get_for_action("search.toggle-highlight").bind_shortcut_label(
            self._highlight_shortcut_label, hide_when_disabled=True
        )
        for toggle in (self._whole_word, self._match_case, self._highlight):
            self._connect(toggle, "toggled", self._on_query_option_toggled)
        self._search_entry.bind_property(
            "sensitive",
            self._query_options_menu,
            "sensitive",
            GObject.BindingFlags.SYNC_CREATE,
        )

    def _setup_search_layout(self) -> None:
        layout = self._search_header.get_layout_manager()
        assert isinstance(layout, Gtk.GridLayout)
        query = layout.get_layout_child(self._query_box)
        actions = layout.get_layout_child(self._search_actions)

        # GtkBuilder's <layout> properties have no object IDs for setters.
        compact_breakpoint = self._compact_breakpoint
        for widget, prop, value in (
            (query, "row", 1),
            (query, "column", 0),
            (query, "column-span", 2),
            (actions, "column", 1),
        ):
            compact_breakpoint.add_setter(
                widget, prop, GObject.Value(GObject.TYPE_INT, value)
            )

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
            results = self._results_listbox
            rows = list(self._iter_result_rows())
            for row in rows:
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
        self._search_entry.set_text("")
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

        self._results_listbox.set_placeholder(self._status_page)
        self._results_listbox.set_header_func(self._header_func)
        self._results_scrolled.get_vadjustment().set_value(0)
        self._set_placeholder_mode(PlaceholderMode.INITIAL)

    def _stop_search(self) -> None:
        iterator = self._results_iterator
        self._results_iterator = None
        if isinstance(iterator, Generator):
            iterator.close()

    def _remove_results(self) -> None:
        self._stop_search()

        self._results_listbox.set_header_func(None)
        for row in self._iter_result_rows():
            row.run_destroy()
        self._results_listbox.remove_all()

    def _iter_result_rows(self) -> Iterator[ResultRow]:
        for row in iterate_listbox_children(self._results_listbox):
            assert isinstance(row, ResultRow)
            yield row

    def _search_state_changed(self) -> None:
        self._search_params_changed = True
        self._search_button.set_sensitive(True)

    def _on_contact_changed(
        self, contact_filter: SearchContactFilter, refresh_results: bool
    ) -> None:
        self._search_filters.set_contact(
            *contact_filter.get_contact(), refresh_results=refresh_results
        )

    def _on_use_query_toggled(self, toggle: Gtk.ToggleButton) -> None:
        use_query = toggle.get_active()
        entry = self._search_entry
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
            self._search_entry.get_text()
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
            for row in self._iter_result_rows():
                row.set_highlight(pattern)
            return

        if self._search_entry.get_text() and self._use_query.get_active():
            self._search_state_changed()
            self._search()

    def _set_missing_query(self, missing: bool) -> None:
        box = self._query_entry_box
        if missing:
            box.add_css_class(CSS_CLASS_FIELD_MISSING)
        else:
            box.remove_css_class(CSS_CLASS_FIELD_MISSING)

    def _search(self) -> None:
        if not self._search_params_changed:
            return

        use_query = self._use_query.get_active()
        text = self._search_entry.get_text() if use_query else ""
        if use_query and not text:
            self._set_missing_query(True)
            return

        search_filter = self._search_filters.get_filters()
        self._search_params_changed = False
        self._search_button.set_sensitive(False)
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
            self._status_page.set_title(_("Searching…"))
            self._status_page.set_description(None)
            self._status_page.set_paintable(
                Adw.SpinnerPaintable(widget=self._status_page)
            )
            return

        if placeholder_mode == PlaceholderMode.NO_RESULTS:
            text = _("No Results Found")
            description = _("Try a different search")
        else:
            # PlaceholderMode.INITIAL
            text = _("Search")
            description = _("Search in chats…")

        self._status_page.set_icon_name("lucide-search-symbolic")
        self._status_page.set_title(text)
        self._status_page.set_description(description)

    def _add_results(self) -> None:
        assert self._results_iterator is not None
        has_results = False
        highlight = self._result_pattern if self._highlight.get_active() else None
        for message in itertools.islice(self._results_iterator, 25):
            if message.get_last_correction() is not None:
                continue
            if message.correction_id:
                original = app.storage.archive.get_corrected_message(message)
                if original is None:
                    continue
                latest = original.get_last_correction()
                assert latest is not None
                if message.pk != latest.pk:
                    continue

            result_row = ResultRow(message, highlight)
            self._results_listbox.append(result_row)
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
        self._search_entry.grab_focus()

    def _select_current_chat(self) -> None:
        contact = app.window.get_control().get_contact()
        if contact is None:
            self._contact_filter.select(None, None)
        else:
            self._contact_filter.select(contact.account, contact.jid)
