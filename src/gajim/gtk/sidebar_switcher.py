# SPDX-FileCopyrightText: Contributors to Gajim <https://gajim.org/>
#
# SPDX-License-Identifier: GPL-3.0-only

from __future__ import annotations

from typing import Any
from typing import cast

from gi.repository import Adw
from gi.repository import GLib
from gi.repository import GObject
from gi.repository import Gtk
from gi.repository import Pango

from gajim.common import app

from gajim.gtk.const import MIN_WINDOW_HEIGHT
from gajim.gtk.const import MIN_WINDOW_WIDTH
from gajim.gtk.settings import GajimPreferencePage
from gajim.gtk.util.classes import SignalManager

_ROOT = "__main"


class SideBarMenuItem(Gtk.ListBoxRow):
    def __init__(
        self,
        key: str,
        title: str,
        group: str | None = None,
        icon_name: str | None = None,
        action: str | None = None,
        action_param: GLib.Variant | None = None,
        children: list[SideBarMenuItem] | None = None,
        visible: bool = True,
        user_data: Any = None,
    ) -> None:
        Gtk.ListBoxRow.__init__(self)

        self.key = key
        self.title = title
        self.children = children
        self.group = group
        self.action = action
        self.action_param = action_param
        self.user_data = user_data
        self.parent_item: SideBarMenuItem | None = None
        for child in children or []:
            child.parent_item = self

        box = Gtk.Box(spacing=12)
        if icon_name is not None:
            image = Gtk.Image.new_from_icon_name(icon_name)
            box.append(image)

        self._label = Gtk.Label(
            label=title,
            xalign=0,
            hexpand=True,
            ellipsize=Pango.EllipsizeMode.END,
            max_width_chars=20,
        )
        box.append(self._label)

        self._suffix_image = Gtk.Image.new_from_icon_name(
            "lucide-chevron-right-symbolic"
        )
        self._suffix_image.set_visible(bool(self.children))
        box.append(self._suffix_image)

        self.set_child(box)
        self.set_visible(visible)

    @classmethod
    def from_pref_page(
        cls,
        *,
        page: type[GajimPreferencePage] | GajimPreferencePage,
        tag_prefix: str = "",
        user_data: Any = None,
    ) -> SideBarMenuItem:
        return cls(
            key=f"{tag_prefix}{page.key}",
            title=page.label,
            icon_name=page.icon_name,
            user_data=user_data,
        )

    def append_menu(self, menu: SideBarMenuItem) -> None:
        if self.children is None:
            self.children = []
        menu.parent_item = self
        self.children.append(menu)
        self._suffix_image.set_visible(True)

    def set_label(self, label: str) -> None:
        self.title = label
        self._label.set_label(label)


class ItemHeader(Gtk.Box):
    def __init__(self, label_text: str) -> None:
        Gtk.Box.__init__(self, hexpand=True)
        self.add_css_class("sidebar-row-header")
        label = Gtk.Label(label=label_text)
        self.append(label)


class SideBarSwitcher(Adw.Bin, SignalManager):
    __gtype_name__ = "SideBarSwitcher"

    __gsignals__ = {
        # (item, reveal): reveal asks to show the page in a collapsed view
        "prepare": (GObject.SignalFlags.RUN_LAST, None, (SideBarMenuItem, bool)),
    }

    width = GObject.Property(type=int, default=-1)

    def __init__(self, title: str = "", width: int = -1) -> None:
        Adw.Bin.__init__(self)
        SignalManager.__init__(self)

        self.set_property("width", width)

        self._nav = Adw.NavigationView()
        self.set_child(self._nav)

        self._menu: list[SideBarMenuItem] = []
        self._lists: dict[str, Gtk.ListBox] = {}
        self._root_page = self._add_list_page(_ROOT, title)

    def run_destroy(self) -> None:
        self._disconnect_all()
        self._menu.clear()
        app.check_finalize(self)

    def get_menu(self) -> list[SideBarMenuItem]:
        return self._menu

    def get_title(self) -> str:
        return self._root_page.get_title()

    def set_title(self, title: str) -> None:
        self._root_page.set_title(title)

    def set_menu(self, menu: list[SideBarMenuItem], *, visible: bool = True) -> None:
        self._menu = menu
        self._append_menus(menu, self._lists[_ROOT], visible)
        self._select_first_menu_item()

    def _append_menus(
        self,
        menu: list[SideBarMenuItem],
        listbox: Gtk.ListBox,
        visible: bool = True,
    ) -> None:
        for m in menu:
            if not visible:
                m.set_visible(False)
            listbox.append(m)
            if m.children:
                self._add_list_page(m.key, m.title)
                self._append_menus(m.children, self._lists[m.key], visible)

    def _add_list_page(self, key: str, title: str) -> Adw.NavigationPage:
        listbox = Gtk.ListBox(vexpand=True)
        listbox.add_css_class("sidebar-switcher")
        listbox.add_css_class("navigation-sidebar")
        listbox.set_size_request(self.width, -1)
        listbox.set_header_func(self._sidebar_header_func)
        self._connect(listbox, "row-activated", self._on_row_activated)
        self._lists[key] = listbox

        scrolled = Gtk.ScrolledWindow(
            hscrollbar_policy=Gtk.PolicyType.NEVER, child=listbox, vexpand=True
        )
        toolbar = Adw.ToolbarView(content=scrolled)
        toolbar.add_top_bar(Adw.HeaderBar())
        page = Adw.NavigationPage(title=title, tag=key, child=toolbar)
        self._nav.add(page)
        return page

    def _remove_list_page(self, key: str) -> None:
        self._disconnect_object(self._lists.pop(key))
        page = self._nav.find_page(key)
        assert page is not None
        if self._nav.get_visible_page() == page:
            self._nav.pop()
        self._nav.remove(page)

    def append_menu(self, menu: SideBarMenuItem) -> None:
        self._append_menus([menu], self._lists[_ROOT])
        self._menu.append(menu)

    def remove_menu(self, key: str) -> None:
        item = self._find_menu_item_by_key(key)
        if item is None:
            raise ValueError

        self._menu.remove(item)
        self._lists[_ROOT].remove(item)
        if item.children:
            self._remove_list_page(key)

    def set_item_label(self, key: str, label: str) -> None:
        item = self._find_menu_item_by_key(key)
        if item is None:
            raise ValueError

        item.set_label(label)
        if item.children:
            page = self._nav.find_page(key)
            assert page is not None
            page.set_title(label)

    def _select_first_menu_item(self) -> None:
        index = 0
        while row := self._lists[_ROOT].get_row_at_index(index):
            index += 1
            if row.get_visible():
                GLib.idle_add(self._activate_item, cast(SideBarMenuItem, row), False)
                return

    def _open_submenu(self, item: SideBarMenuItem) -> None:
        if self._nav.get_visible_page_tag() != item.key:
            self._nav.push_by_tag(item.key)

    def _find_menu_item_by_key(self, key: str) -> SideBarMenuItem | None:
        def _find(menu: list[SideBarMenuItem]) -> SideBarMenuItem | None:
            for m in menu:
                if m.key == key:
                    return m

                if m.children:
                    res = _find(m.children)
                    if res is not None:
                        return res

        return _find(self._menu)

    def set_item_visible(self, key: str, state: bool) -> None:
        menu_item = self._find_menu_item_by_key(key)
        if menu_item is None:
            raise ValueError
        menu_item.set_visible(state)

    def activate_item(self, key: str, *, reveal: bool = True) -> None:
        menu_item = self._find_menu_item_by_key(key)
        if menu_item is None:
            raise ValueError

        if menu_item.children:
            self._open_submenu(menu_item)
            return

        if menu_item.parent_item is not None:
            self._open_submenu(menu_item.parent_item)
        elif self._nav.get_visible_page_tag() != _ROOT:
            self._nav.pop_to_tag(_ROOT)

        GLib.idle_add(self._activate_item, menu_item, reveal)

    def _activate_item(self, item: SideBarMenuItem, reveal: bool) -> bool:
        cast(Gtk.ListBox, item.get_parent()).select_row(item)
        self._activate(item, reveal)
        return GLib.SOURCE_REMOVE

    @staticmethod
    def _sidebar_header_func(
        item: SideBarMenuItem, before: SideBarMenuItem | None
    ) -> None:
        if before is None:
            if item.group:
                item.set_header(ItemHeader(label_text=item.group))
            else:
                item.set_header(None)

        else:
            if before.group == item.group:
                item.set_header(None)
            else:
                item.set_header(ItemHeader(label_text=item.group or "Unknown"))

    def _on_row_activated(self, _listbox: Gtk.ListBox, item: SideBarMenuItem) -> None:
        self._activate(item, reveal=True)

    def _activate(self, item: SideBarMenuItem, reveal: bool) -> None:
        self.emit("prepare", item, reveal)

        if item.action is not None:
            app.app.activate_action(item.action, item.action_param)
        elif item.children:
            self._open_submenu(item)


class SideBarSplitView(Adw.BreakpointBin, SignalManager):
    def __init__(self, switcher: SideBarSwitcher, content: Adw.NavigationView) -> None:
        Adw.BreakpointBin.__init__(self)
        SignalManager.__init__(self)

        self._switcher = switcher
        self._content = content
        self._sidebar_page = Adw.NavigationPage(
            title=switcher.get_title(), tag="sidebar", child=switcher
        )
        content_page = Adw.NavigationPage(title=" ", tag="content", child=content)

        self._split_view = Adw.NavigationSplitView(
            sidebar=self._sidebar_page, content=content_page
        )
        self.set_child(self._split_view)
        # Runs after the owner's prepare handler, which may still add pages
        self._connect_after(switcher, "prepare", self._on_prepare)

        self.set_size_request(MIN_WINDOW_WIDTH, MIN_WINDOW_HEIGHT)
        condition = Adw.BreakpointCondition.parse("max-width: 560sp")
        assert condition is not None
        narrow = Adw.Breakpoint.new(condition)
        narrow.add_setter(
            self._split_view, "collapsed", GObject.Value(GObject.TYPE_BOOLEAN, True)
        )
        self.add_breakpoint(narrow)

    def run_destroy(self) -> None:
        self._disconnect_all()
        del self._switcher
        del self._content
        app.check_finalize(self)

    def set_title(self, title: str) -> None:
        self._sidebar_page.set_title(title)
        self._switcher.set_title(title)

    def _on_prepare(
        self, switcher: SideBarSwitcher, item: SideBarMenuItem, reveal: bool
    ) -> None:
        if item.action is not None:
            return

        if item.children:
            if not self._split_view.get_collapsed():
                switcher.activate_item(item.children[0].key)
            return

        self._content.replace_with_tags([item.key])
        if reveal:
            self._split_view.set_show_content(True)
