# SPDX-FileCopyrightText: Contributors to Gajim <https://gajim.org/>
#
# SPDX-License-Identifier: GPL-3.0-only

from __future__ import annotations

from typing import TYPE_CHECKING

import logging
import sys
from dataclasses import dataclass
from dataclasses import field
from dataclasses import replace
from enum import IntEnum

from gi.repository import Adw
from gi.repository import Gio
from gi.repository import GLib
from gi.repository import GObject
from gi.repository import Gtk

from gajim.common import app
from gajim.common.i18n import _

from gajim.gtk.search_window import SearchWindow
from gajim.gtk.util.classes import SignalManager

if TYPE_CHECKING:
    from gajim.common.setting_values import IntSettings
    from gajim.common.storage.archive.models import Message

    from gajim.gtk.main import MainWindow
    from gajim.gtk.main_stack import MainStack
    from gajim.gtk.search_view import SearchView

log = logging.getLogger("gajim.gtk.main_window_layout")


@dataclass(frozen=True, eq=False)
class WidthSpec:
    minimum: int
    maximum: int

    def clamp(self, px: int) -> int:
        return min(max(px, self.minimum), self.maximum)


CHAT_LIST = WidthSpec(250, 400)
ROSTER = WidthSpec(250, 400)

HANDLE = 1
SIDEBAR = 50
CHAT_MIN = 360
CHAT_WITH_LIST_MIN = CHAT_MIN + HANDLE + CHAT_LIST.minimum
CHAT_WITH_ROSTER_MIN = CHAT_MIN + HANDLE + ROSTER.minimum
THREE_COLUMN_MIN = CHAT_WITH_LIST_MIN + HANDLE + ROSTER.minimum
FIT_WIDTHS = (CHAT_WITH_LIST_MIN, CHAT_WITH_ROSTER_MIN, THREE_COLUMN_MIN)

# At or below this width the chat list and the chat stack share one column.
DOUBLE_MIN = 800
SIDEBAR_COLLAPSE = 560


def fits(width: int, minimum: int) -> bool:
    return width <= 0 or width >= minimum


class RosterMode(IntEnum):
    HIDDEN = 0
    BESIDE = 1
    COVER = 2


@dataclass(frozen=True)
class Intent:
    chat_list: bool = True
    roster: bool = True
    search: bool = False
    chat_list_in_narrow: bool = False
    roster_cover: bool = False
    focus: bool = False


@dataclass(frozen=True)
class Context:
    has_chat: bool = False
    groupchat: bool = False


@dataclass(frozen=True)
class Shown:
    chat_list: bool
    chat_stack: bool
    search: bool
    roster: RosterMode
    narrow: bool
    chat_banner: bool

    @property
    def both_columns(self) -> bool:
        return self.chat_list and self.chat_stack


def resolve_layout(intent: Intent, context: Context, width: int, narrow: bool) -> Shown:
    wants_chat_list = intent.chat_list and not intent.focus
    chat_stack = not narrow or intent.focus or not intent.chat_list_in_narrow
    chat_list = (
        not chat_stack
        if narrow
        else wants_chat_list and fits(width, CHAT_WITH_LIST_MIN)
    )
    show_roster = intent.roster and context.groupchat and not intent.search
    roster = RosterMode.HIDDEN

    if show_roster and chat_stack and not (narrow and wants_chat_list):
        minimum = THREE_COLUMN_MIN if wants_chat_list else CHAT_WITH_ROSTER_MIN
        if fits(width, minimum):
            roster = RosterMode.BESIDE
        elif narrow and intent.roster_cover:
            roster = RosterMode.COVER

    return Shown(
        chat_list=chat_list,
        chat_stack=chat_stack,
        search=intent.search,
        roster=roster,
        narrow=narrow,
        chat_banner=not intent.focus,
    )


@dataclass
class Pane:
    widget: Gtk.Paned
    spec: WidthSpec
    side: Gtk.PackType
    setting: IntSettings
    observed: int = 0
    pending: bool = False
    _saved_width: int = field(init=False)

    def __post_init__(self) -> None:
        self._saved_width = self.spec.clamp(app.settings.get(self.setting))

    def size(self) -> int:
        position = self.widget.get_position()
        if self.side == Gtk.PackType.START:
            return position
        return self.widget.get_width() - position - HANDLE

    def save_width(self) -> None:
        if not self.pending and self.widget.get_width() > HANDLE:
            self._saved_width = self.spec.clamp(self.size())
        app.settings.set(self.setting, self._saved_width)

    def resize(self, size: int, other_min: int) -> None:
        available = self.widget.get_width() - HANDLE
        upper = min(self.spec.maximum, available - other_min)
        if upper < self.spec.minimum:
            return
        size = min(max(size, self.spec.minimum), upper)
        pos = size if self.side == Gtk.PackType.START else available - size
        if self.widget.get_position() != pos:
            self.widget.set_position(pos)

    def clamp(self, other_min: int) -> None:
        self.resize(self.size(), other_min)

    def restore_on_allocate(self, pspec: GObject.ParamSpec, other_min: int) -> bool:
        if not self.pending or pspec.name != "max-position":
            return False
        self.pending = False
        self.observed = self._saved_width
        self.resize(self._saved_width, other_min)
        return True


class MainWindowLayout(SignalManager):
    def __init__(
        self,
        window: MainWindow,
        split_view: Adw.OverlaySplitView,
        main_stack: MainStack,
        header_bar: Adw.HeaderBar,
        sidebar_button: Gtk.Button,
    ) -> None:
        SignalManager.__init__(self)
        self._window = window
        self._split_view = split_view
        self._main_stack = main_stack
        self._header_bar = header_bar
        self._sidebar_button = sidebar_button
        self._chat_page = main_stack.get_chat_page()
        self._chat_stack = self._chat_page.get_chat_stack()
        self._search_window: SearchWindow | None = None

        self._intent = Intent(
            roster=not app.settings.get("hide_groupchat_occupants_list")
        )
        self._chat_list_pane = Pane(
            self._chat_page,
            CHAT_LIST,
            Gtk.PackType.START,
            "chat_handle_position",
        )
        self._roster_pane = Pane(
            self._chat_stack.get_chat_control().get_roster_paned(),
            ROSTER,
            Gtk.PackType.END,
            "groupchat_roster_width",
        )

        self._chat_list_action = Gio.SimpleAction.new_stateful(
            "chat-list-visible", None, GLib.Variant("b", True)
        )
        self._connect(
            self._chat_list_action, "change-state", self._on_chat_list_visible
        )
        window.add_action(self._chat_list_action)

        self._focus_action = Gio.SimpleAction.new_stateful(
            "focus-mode", None, GLib.Variant("b", False)
        )
        self._connect(self._focus_action, "notify::state", self._on_focus_mode_changed)
        window.add_action(self._focus_action)

        toggle_roster = Gio.SimpleAction.new("toggle-roster", None)
        self._connect(toggle_roster, "activate", self.toggle_roster)
        window.add_action(toggle_roster)

        if sys.platform not in ("win32", "darwin"):
            header_action = app.settings.create_action("show_header_bar")
            self._connect(header_action, "notify::state", self._update_header_bar)
            window.add_action(header_action)

        self._connect(main_stack, "notify::visible-child-name", self._update_navigation)
        self._connect(split_view, "notify::show-sidebar", self._update_sidebar_button)
        self._connect(sidebar_button, "clicked", self._toggle_sidebar)

        self._connect(self._chat_page, "chat-selected", self.show_chat_stack)
        self._connect(self._chat_stack, "activity-page-shown", self.show_chat_stack)
        self._connect(self._chat_stack, "content-changed", self.commit)
        search_view = self._chat_stack.get_search_view()
        self._connect(search_view, "hide-search", self.hide_search)
        self._connect(search_view, "pop-out", self._on_pop_out_search)
        self._connect(search_view, "message-activated", self._on_message_activated)

        for signal in ("notify::position", "notify::max-position"):
            self._connect(self._chat_page, signal, self._on_chat_list_paned)
            self._connect(self._roster_pane.widget, signal, self._on_roster_paned)

        self._shown = self._resolve(was_narrow=False)
        self._apply()
        self._sync_actions()
        self._update_navigation()

        fit_widths = {SIDEBAR + width - 1 for width in FIT_WIDTHS}
        widths = {DOUBLE_MIN, SIDEBAR_COLLAPSE, *fit_widths}
        for px in sorted(widths, reverse=True):
            adw_breakpoint = Adw.Breakpoint.new(
                Adw.BreakpointCondition.parse(f"max-width: {px}px")
            )
            self._connect(adw_breakpoint, "apply", self._on_breakpoint)
            self._connect(adw_breakpoint, "unapply", self._on_breakpoint)
            window.add_breakpoint(adw_breakpoint)

    def run_destroy(self) -> None:
        self._disconnect_all()
        if self._search_window is not None:
            self._search_window.close()

    def show_page_list(self) -> None:
        self._focus_action.change_state(GLib.Variant("b", False))
        self._set_chat_list_visible(True)

    def _set_chat_list_visible(self, visible: bool) -> None:
        if self._shown.narrow:
            self._set(chat_list_in_narrow=visible)
        else:
            self._set(chat_list=visible)

    def show_chat_stack(self, *_args: object) -> None:
        self._set(search=False, chat_list_in_narrow=False, roster_cover=False)

    def toggle_roster(self, *_args: object) -> None:
        if self._shown.roster != RosterMode.HIDDEN:
            self._set(roster=False, roster_cover=False)
        else:
            beside_chat_list = not self._shown.narrow and fits(
                self._content_width(), THREE_COLUMN_MIN
            )
            self._set(
                roster=True,
                chat_list=self._intent.chat_list
                and (beside_chat_list or self._intent.focus),
                search=False,
                chat_list_in_narrow=False,
                roster_cover=self._shown.narrow,
            )
        app.settings.set("hide_groupchat_occupants_list", not self._intent.roster)

    def show_search(self) -> None:
        search_view = self._chat_stack.get_search_view()
        if self._search_window is not None:
            self._search_window.present()
            search_view.set_focus()
            return
        contact = self._chat_stack.get_chat_control().get_contact()
        context = (None, None) if contact is None else (contact.account, contact.jid)
        search_view.set_context(*context)

        if not self._shown.search:
            search_view.select_chat_contact()
        self._show_docked_search()

    def _show_docked_search(self) -> None:
        self._main_stack.show_chat_page()
        self._set(search=True, chat_list_in_narrow=False, roster_cover=False)
        self._chat_stack.get_search_view().set_focus()

    def hide_search(self, *_args: object) -> bool:
        if not self._intent.search:
            return False
        self._set(search=False)
        return True

    def close_sidebar_or_search(self) -> bool:
        if self._split_view.get_collapsed() and self._split_view.get_show_sidebar():
            self._split_view.set_show_sidebar(False)
            return True
        return self.hide_search()

    def _on_focus_mode_changed(
        self, action: Gio.SimpleAction, _pspec: GObject.ParamSpec
    ) -> None:
        state = action.get_state()
        assert state is not None
        self._set(focus=state.get_boolean())

    def _update_navigation(self, *_args: object) -> None:
        collapsed = self._split_view.get_collapsed()
        page = self._main_stack.get_visible_child_name()
        show_sidebar = not self._intent.focus and (
            not collapsed or page not in ("chats", "account")
        )
        self._split_view.set_show_sidebar(show_sidebar)
        self._sidebar_button.set_visible(collapsed and not self._intent.focus)
        self._update_sidebar_button()
        self._update_header_bar()

    def _update_header_bar(self, *_args: object) -> None:
        if sys.platform not in ("win32", "darwin"):
            self._header_bar.set_visible(
                self._split_view.get_collapsed() or app.settings.get("show_header_bar")
            )

    def _update_sidebar_button(self, *_args: object) -> None:
        if self._split_view.get_show_sidebar():
            icon_name = "lucide-panel-left-close-symbolic"
            tooltip = _("Hide Sidebar")
        else:
            icon_name = "lucide-panel-left-open-symbolic"
            tooltip = _("Show Sidebar")
        self._sidebar_button.set_icon_name(icon_name)
        self._sidebar_button.set_tooltip_text(tooltip)

    def _toggle_sidebar(self, _button: Gtk.Button) -> None:
        self._split_view.set_show_sidebar(not self._split_view.get_show_sidebar())

    def _on_chat_list_visible(
        self, _action: Gio.SimpleAction, value: GLib.Variant
    ) -> None:
        self._set_chat_list_visible(value.get_boolean())

    def _on_breakpoint(self, _breakpoint: Adw.Breakpoint) -> None:
        width = self._window.get_width()
        if width <= 0:
            return
        self._split_view.set_collapsed(width <= SIDEBAR_COLLAPSE)
        self.commit()

    def _on_message_activated(
        self, _search_view: SearchView, account: str, message: Message
    ) -> None:
        if self._search_window is not None:
            self._window.present()
        self._window.scroll_to_message(account, message)

    def _on_pop_out_search(self, *_args: object) -> None:
        if self._search_window is None:
            search_view = self._chat_stack.undock_search()
            self._search_window = SearchWindow(search_view, self._on_search_docked)
            self.show_chat_stack()
        self.show_search()

    def _on_search_docked(self, show: bool) -> None:
        self._search_window = None
        self._chat_stack.dock_search()
        if show:
            self._window.present()
            self._show_docked_search()

    def _set(self, **changes: object) -> None:
        self._intent = replace(self._intent, **changes)
        self.commit()

    def _content_width(self) -> int:
        width = self._window.get_width()
        if self._split_view.get_collapsed():
            return width
        return max(0, width - SIDEBAR)

    def _resolve(self, was_narrow: bool) -> Shown:
        context = self._chat_stack.get_layout_context()
        width = self._window.get_width()
        narrow = was_narrow if width <= 0 else width <= DOUBLE_MIN
        if narrow and not was_narrow:
            self._intent = replace(
                self._intent,
                chat_list_in_narrow=not (context.has_chat or self._intent.search),
                roster_cover=False,
            )
        return resolve_layout(self._intent, context, self._content_width(), narrow)

    def commit(self, *_args: object) -> None:
        shown = self._resolve(was_narrow=self._shown.narrow)
        if shown != self._shown:
            self.save_widths()
            previous = self._shown
            self._shown = shown
            self._apply(previous)
        self._sync_actions()
        self._update_navigation()

    def _apply(self, previous: Shown | None = None) -> None:
        shown = self._shown
        if previous is None or previous.both_columns != shown.both_columns:
            self._chat_list_pane.pending = shown.both_columns
        if previous is None or previous.roster != shown.roster:
            self._roster_pane.pending = shown.roster == RosterMode.BESIDE
        self._chat_stack.apply_layout(shown)
        self._chat_page.set_columns(shown.chat_list, shown.chat_stack)
        log.debug("Layout: %s", shown)

    def _sync_actions(self) -> None:
        self._chat_list_action.set_state(GLib.Variant("b", self._shown.chat_list))

    def _chat_list_end_min(self) -> int:
        if self._shown.roster == RosterMode.BESIDE:
            return CHAT_WITH_ROSTER_MIN
        return CHAT_MIN

    def save_widths(self) -> None:
        if self._shown.both_columns:
            self._chat_list_pane.save_width()
        if self._shown.roster == RosterMode.BESIDE:
            self._roster_pane.save_width()

    def _on_chat_list_paned(self, _paned: Gtk.Paned, pspec: GObject.ParamSpec) -> None:
        if not self._shown.both_columns:
            return
        pane = self._chat_list_pane
        end_min = self._chat_list_end_min()
        if not pane.restore_on_allocate(pspec, end_min):
            pane.clamp(end_min)

    def _on_roster_paned(self, paned: Gtk.Paned, pspec: GObject.ParamSpec) -> None:
        if paned.get_width() <= HANDLE or self._shown.roster != RosterMode.BESIDE:
            return

        pane = self._roster_pane
        if pane.restore_on_allocate(pspec, CHAT_MIN):
            return
        size = pane.spec.clamp(pane.size())
        grow = size - pane.observed
        pane.observed = size
        chat = paned.get_width() - HANDLE - size
        chat_list_size = self._chat_list_pane.size()
        steal = min(grow, CHAT_MIN - chat, chat_list_size - CHAT_LIST.minimum)

        if self._shown.both_columns and steal > 0:
            self._chat_list_pane.resize(
                chat_list_size - steal, self._chat_list_end_min()
            )
            return

        pane.clamp(CHAT_MIN)
