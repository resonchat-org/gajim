# SPDX-FileCopyrightText: Contributors to Gajim <https://gajim.org/>
#
# SPDX-License-Identifier: GPL-3.0-only

from __future__ import annotations

from typing import TYPE_CHECKING

import logging
import sys
from dataclasses import dataclass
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

if TYPE_CHECKING:
    from gajim.gtk.chat_stack import ChatStack
    from gajim.gtk.main_stack import MainStack

log = logging.getLogger("gajim.gtk.main_window_layout")


@dataclass(frozen=True, eq=False)
class WidthSpec:
    minimum: int
    maximum: int

    def clamp(self, px: int) -> int:
        return min(max(px, self.minimum), self.maximum)


CHAT_LIST = WidthSpec(250, 400)
CHAT = WidthSpec(360, 100_000)
ROSTER = WidthSpec(250, 400)

HANDLE = 1
SIDEBAR = 50
# At or below this width the chat list and the chat stack share one column.
DOUBLE_MIN = 800
SIDEBAR_COLLAPSE = 560

# Side panels in the order they give way when the window gets narrower.
DROP_ORDER = (ROSTER, CHAT_LIST)
FIT_STEPS = ((CHAT, ROSTER), (CHAT_LIST, CHAT), (CHAT_LIST, CHAT, ROSTER))


def min_width(*specs: WidthSpec) -> int:
    return sum(spec.minimum for spec in specs) + HANDLE * (len(specs) - 1)


def fits(width: int, *specs: WidthSpec) -> bool:
    return width <= 0 or width >= min_width(*specs)


class Band(IntEnum):
    DOUBLE = 0
    SINGLE = 1


class SingleColumn(IntEnum):
    CHAT_STACK = 0
    CHAT_LIST = 1


class RosterMode(IntEnum):
    HIDDEN = 0
    BESIDE = 1
    COVER = 2


@dataclass(frozen=True)
class Intent:
    chat_list: bool = True
    roster: bool = True
    search: bool = False
    single_column: SingleColumn = SingleColumn.CHAT_STACK
    roster_cover: bool = False
    focus: bool = False

    def wants_chat_list(self) -> bool:
        return self.chat_list and not self.focus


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


class BandPolicy:
    def enter(self, intent: Intent, context: Context) -> Intent:
        return intent

    def resolve(self, intent: Intent, context: Context, width: int) -> Shown:
        raise NotImplementedError


class LayoutWide(BandPolicy):
    def resolve(self, intent: Intent, context: Context, width: int) -> Shown:
        panels: list[WidthSpec] = []
        if intent.wants_chat_list():
            panels.append(CHAT_LIST)
        if intent.roster and context.groupchat and not intent.search:
            panels.append(ROSTER)

        for spec in DROP_ORDER:
            if fits(width, CHAT, *panels):
                break
            if spec in panels:
                panels.remove(spec)

        return Shown(
            chat_list=CHAT_LIST in panels,
            chat_stack=True,
            search=intent.search,
            roster=RosterMode.BESIDE if ROSTER in panels else RosterMode.HIDDEN,
            narrow=False,
            chat_banner=not intent.focus,
        )


class LayoutNarrow(BandPolicy):
    def enter(self, intent: Intent, context: Context) -> Intent:
        if context.has_chat or intent.search:
            column = SingleColumn.CHAT_STACK
        else:
            column = SingleColumn.CHAT_LIST
        return replace(intent, single_column=column, roster_cover=False)

    def resolve(self, intent: Intent, context: Context, width: int) -> Shown:
        column = SingleColumn.CHAT_STACK if intent.focus else intent.single_column
        # An open chat list keeps the roster hidden, so that it never comes
        # back when the window gets narrower.
        if not (
            intent.roster
            and context.groupchat
            and not intent.search
            and not intent.wants_chat_list()
            and column == SingleColumn.CHAT_STACK
        ):
            roster = RosterMode.HIDDEN
        elif fits(width, CHAT, ROSTER):
            roster = RosterMode.BESIDE
        elif intent.roster_cover:
            roster = RosterMode.COVER
        else:
            roster = RosterMode.HIDDEN

        return Shown(
            chat_list=column == SingleColumn.CHAT_LIST,
            chat_stack=column == SingleColumn.CHAT_STACK,
            search=intent.search,
            roster=roster,
            narrow=True,
            chat_banner=not intent.focus,
        )


@dataclass
class Pane:
    spec: WidthSpec
    side: Gtk.PackType
    last: int
    observed: int = 0
    pending: bool = False

    def size(self, paned: Gtk.Paned) -> int:
        if self.side == Gtk.PackType.START:
            return paned.get_position()
        return paned.get_width() - paned.get_position() - HANDLE

    def remember(self, paned: Gtk.Paned) -> None:
        if paned.get_width() > HANDLE:
            self.last = self.spec.clamp(self.size(paned))

    def resize(self, paned: Gtk.Paned, size: int, other_min: int) -> None:
        available = paned.get_width() - HANDLE
        upper = min(self.spec.maximum, available - other_min)
        if upper < self.spec.minimum:
            return
        size = min(max(size, self.spec.minimum), upper)
        pos = size if self.side == Gtk.PackType.START else available - size
        if paned.get_position() != pos:
            paned.set_position(pos)

    def clamp(self, paned: Gtk.Paned, other_min: int) -> None:
        self.resize(paned, self.size(paned), other_min)

    def restore_on_allocate(
        self, paned: Gtk.Paned, pspec: GObject.ParamSpec, other_min: int
    ) -> bool:
        if not self.pending or pspec.name != "max-position":
            return False
        self.pending = False
        self.observed = self.last
        self.resize(paned, self.last, other_min)
        return True


class MainWindowLayout:
    def __init__(
        self,
        window: Adw.ApplicationWindow,
        split_view: Adw.OverlaySplitView,
        main_stack: MainStack,
        header_bar: Adw.HeaderBar,
        sidebar_button: Gtk.Button,
    ) -> None:
        self._window = window
        self._split_view = split_view
        self._main_stack = main_stack
        self._header_bar = header_bar
        self._sidebar_button = sidebar_button
        self._chat_page = main_stack.get_chat_page()
        self._chat_stack = self._chat_page.get_chat_stack()
        self._roster_paned = self._chat_stack.get_chat_control().get_roster_paned()
        self._search_window: SearchWindow | None = None

        self._policies: dict[Band, BandPolicy] = {
            Band.DOUBLE: LayoutWide(),
            Band.SINGLE: LayoutNarrow(),
        }
        self._band = Band.DOUBLE
        self._intent = Intent(
            roster=not app.settings.get("hide_groupchat_occupants_list")
        )
        self._chat_list_pane = Pane(
            CHAT_LIST,
            Gtk.PackType.START,
            CHAT_LIST.clamp(app.settings.get("chat_handle_position")),
        )
        self._roster_pane = Pane(
            ROSTER,
            Gtk.PackType.END,
            ROSTER.clamp(app.settings.get("groupchat_roster_width")),
        )

        self._chat_list_action = Gio.SimpleAction.new_stateful(
            "chat-list-visible", None, GLib.Variant("b", True)
        )
        self._chat_list_action.connect("change-state", self._on_chat_list_visible)
        window.add_action(self._chat_list_action)

        self._focus_action = Gio.SimpleAction.new_stateful(
            "focus-mode", None, GLib.Variant("b", False)
        )
        self._focus_action.connect("notify::state", self._on_focus_mode_changed)
        window.add_action(self._focus_action)

        if sys.platform not in ("win32", "darwin"):
            header_action = app.settings.create_action("show_header_bar")
            header_action.connect("notify::state", self._update_header_bar)
            window.add_action(header_action)

        main_stack.connect("notify::visible-child-name", self._update_navigation)
        split_view.connect("notify::show-sidebar", self._update_sidebar_button)
        sidebar_button.connect("clicked", self._toggle_sidebar)

        self._chat_stack.connect("content-changed", self._on_content_changed)
        search_view = self._chat_stack.get_search_view()
        search_view.connect("hide-search", self._on_hide_search)
        search_view.connect("pop-out", self._on_pop_out_search)

        for signal in ("notify::position", "notify::max-position"):
            self._chat_page.connect(signal, self._on_chat_list_paned)
            self._roster_paned.connect(signal, self._on_roster_paned)

        self._update_band()
        self._shown = self._resolve()
        self._apply()
        self._sync_actions()
        self._update_navigation()

        fit_widths = {SIDEBAR + min_width(*specs) - 1 for specs in FIT_STEPS}
        widths = {DOUBLE_MIN, SIDEBAR_COLLAPSE, *fit_widths}
        for px in sorted(widths, reverse=True):
            adw_breakpoint = Adw.Breakpoint.new(
                Adw.BreakpointCondition.parse(f"max-width: {px}px")
            )
            adw_breakpoint.connect("apply", self._on_breakpoint)
            adw_breakpoint.connect("unapply", self._on_breakpoint)
            window.add_breakpoint(adw_breakpoint)

    def show_chat_list(self) -> None:
        if self._band == Band.SINGLE:
            self._set(single_column=SingleColumn.CHAT_LIST)
        else:
            self._set(chat_list=True)

    def show_page_list(self) -> None:
        self._focus_action.change_state(GLib.Variant("b", False))
        self.show_chat_list()

    def hide_chat_list(self) -> None:
        if self._band == Band.SINGLE:
            self._set(single_column=SingleColumn.CHAT_STACK)
        else:
            self._set(chat_list=False)

    def show_chat_stack(self) -> None:
        self._set(
            search=False, single_column=SingleColumn.CHAT_STACK, roster_cover=False
        )

    def toggle_roster(self) -> None:
        if self.is_roster_open():
            self._set(roster=False, roster_cover=False)
        else:
            beside_chat_list = self._band == Band.DOUBLE and fits(
                self._content_width(), CHAT_LIST, CHAT, ROSTER
            )
            self._set(
                roster=True,
                chat_list=self._intent.chat_list
                and (beside_chat_list or self._intent.focus),
                search=False,
                single_column=SingleColumn.CHAT_STACK,
                roster_cover=self._band == Band.SINGLE,
            )
        app.settings.set("hide_groupchat_occupants_list", not self._intent.roster)

    def show_search(self) -> None:
        if self._search_window is not None:
            self._search_window.present()
            return
        search_view = self._chat_stack.get_search_view()
        contact = self._chat_stack.get_chat_control().get_contact()
        if contact is not None:
            search_view.set_context(contact.account, contact.jid)

        self._show_docked_search()
        search_view.set_focus()

    def _show_docked_search(self) -> None:
        self._set(
            search=True, single_column=SingleColumn.CHAT_STACK, roster_cover=False
        )

    def hide_search(self) -> bool:
        if not self._intent.search:
            return False
        self._set(search=False)
        return True

    def close_sidebar_or_search(self) -> bool:
        if self._split_view.get_collapsed() and self._split_view.get_show_sidebar():
            self._split_view.set_show_sidebar(False)
            return True
        return self.hide_search()

    def is_chat_list_open(self) -> bool:
        return self._shown.chat_list

    def is_roster_open(self) -> bool:
        return self._shown.roster != RosterMode.HIDDEN

    def is_search_popped_out(self) -> bool:
        return self._search_window is not None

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
            not collapsed
            or page not in ("chats", "account")
            or (page == "chats" and self.is_chat_list_open())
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
        if value.get_boolean():
            self.show_chat_list()
        else:
            self.hide_chat_list()

    def _on_breakpoint(self, _breakpoint: Adw.Breakpoint) -> None:
        width = self._window.get_width()
        if width <= 0:
            return
        self._split_view.set_collapsed(width <= SIDEBAR_COLLAPSE)
        self.commit()

    def _on_content_changed(self, _chat_stack: ChatStack) -> None:
        self.commit()

    def _on_hide_search(self, *_args: object) -> None:
        self.hide_search()

    def _on_pop_out_search(self, *_args: object) -> None:
        self._search_window = SearchWindow(
            self._chat_stack.get_search_view(), self._on_search_docked
        )
        self.show_chat_stack()

    def _on_search_docked(self, show: bool) -> None:
        self._search_window = None
        if show:
            self._show_docked_search()

    def _set(self, **changes: object) -> None:
        self._intent = replace(self._intent, **changes)
        self.commit()

    def _context(self) -> Context:
        return self._chat_stack.get_layout_context()

    def _update_band(self) -> None:
        width = self._window.get_width()
        if width <= 0:
            return
        band = Band.SINGLE if width <= DOUBLE_MIN else Band.DOUBLE
        if band != self._band:
            self._band = band
            self._intent = self._policies[band].enter(self._intent, self._context())

    def _content_width(self) -> int:
        width = self._window.get_width()
        if self._split_view.get_collapsed():
            return width
        return max(0, width - SIDEBAR)

    def _resolve(self) -> Shown:
        return self._policies[self._band].resolve(
            self._intent, self._context(), self._content_width()
        )

    def commit(self) -> None:
        self._update_band()
        shown = self._resolve()
        if shown != self._shown:
            self._remember_widths()
            self._shown = shown
            self._apply()
        self._sync_actions()
        self._update_navigation()

    def _apply(self) -> None:
        shown = self._shown
        self._chat_stack.apply_layout(shown)
        self._chat_page.set_columns(shown.chat_list, shown.chat_stack)
        self._chat_list_pane.pending = shown.chat_list and shown.chat_stack
        self._roster_pane.pending = shown.roster == RosterMode.BESIDE
        log.debug("Band %s, %s", self._band.name, shown)

    def _sync_actions(self) -> None:
        self._chat_list_action.set_state(GLib.Variant("b", self._shown.chat_list))

    def _both_columns(self) -> bool:
        return self._shown.chat_list and self._shown.chat_stack

    def _chat_list_end_min(self) -> int:
        if self._shown.roster == RosterMode.BESIDE:
            return CHAT.minimum + HANDLE + ROSTER.minimum
        return CHAT.minimum

    def _remember_widths(self) -> None:
        if self._both_columns():
            self._chat_list_pane.remember(self._chat_page)
            app.settings.set("chat_handle_position", self._chat_list_pane.last)
        if self._shown.roster == RosterMode.BESIDE:
            self._roster_pane.remember(self._roster_paned)
            app.settings.set("groupchat_roster_width", self._roster_pane.last)

    def _on_chat_list_paned(self, paned: Gtk.Paned, pspec: GObject.ParamSpec) -> None:
        if not self._both_columns():
            return
        pane = self._chat_list_pane
        end_min = self._chat_list_end_min()
        if not pane.restore_on_allocate(paned, pspec, end_min):
            pane.clamp(paned, end_min)

    def _on_roster_paned(self, paned: Gtk.Paned, pspec: GObject.ParamSpec) -> None:
        if paned.get_width() <= HANDLE or self._shown.roster != RosterMode.BESIDE:
            return

        pane = self._roster_pane
        if pane.restore_on_allocate(paned, pspec, CHAT.minimum):
            return
        size = pane.spec.clamp(pane.size(paned))
        grow = size - pane.observed
        pane.observed = size
        chat = paned.get_width() - HANDLE - size
        chat_list_size = self._chat_list_pane.size(self._chat_page)
        steal = min(grow, CHAT.minimum - chat, chat_list_size - CHAT_LIST.minimum)

        if self._both_columns() and steal > 0:
            self._chat_list_pane.resize(
                self._chat_page, chat_list_size - steal, self._chat_list_end_min()
            )
            return

        pane.clamp(paned, CHAT.minimum)
