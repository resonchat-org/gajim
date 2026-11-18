# SPDX-FileCopyrightText: Contributors to Gajim <https://gajim.org/>
#
# SPDX-License-Identifier: GPL-3.0-only

from __future__ import annotations

from collections.abc import Callable

from gi.repository import Adw
from gi.repository import Gtk

from gajim.common.i18n import _

from gajim.gtk.search_view import SearchView
from gajim.gtk.window import GajimAppWindow


class SearchWindow(GajimAppWindow):
    def __init__(
        self, search_view: SearchView, on_docked: Callable[[bool], None]
    ) -> None:
        GajimAppWindow.__init__(
            self,
            name="SearchWindow",
            title=_("Search"),
            default_width=420,
            default_height=600,
            header_bar=True,
        )

        self._search_view: SearchView | None = search_view
        home = search_view.get_parent()
        assert isinstance(home, Gtk.Box)
        self._home = home
        self._on_docked = on_docked

        pop_in_button = Gtk.Button(
            icon_name="lucide-square-arrow-down-left-enter-symbolic",
            tooltip_text=_("Back to Main Window"),
        )
        self._connect(pop_in_button, "clicked", self._on_pop_in_clicked)
        header_bar = self.get_header_bar()
        assert header_bar is not None
        header_bar.pack_start(pop_in_button)

        self._home.remove(search_view)
        search_view.set_popped_out(True)
        self.set_child(search_view)
        self.present()

    def _dock(self, show: bool) -> None:
        if self._search_view is None:
            return

        toolbar_view = self.get_content()
        assert isinstance(toolbar_view, Adw.ToolbarView)
        toolbar_view.set_content(None)
        self._search_view.set_popped_out(False)
        self._home.append(self._search_view)
        self._search_view = None
        self._on_docked(show)

    def _on_pop_in_clicked(self, _button: Gtk.Button) -> None:
        self._dock(True)
        self.close()

    def _cleanup(self) -> None:
        self._dock(False)
