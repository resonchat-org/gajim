# SPDX-FileCopyrightText: Contributors to Gajim <https://gajim.org/>
#
# SPDX-License-Identifier: GPL-3.0-only

from __future__ import annotations

from typing import cast

from collections.abc import Callable

from gi.repository import Adw
from gi.repository import Gdk
from gi.repository import Gio
from gi.repository import GLib
from gi.repository import GObject
from gi.repository import Gtk
from gi.repository import Pango

from gajim.common import app
from gajim.common.const import AvatarSize
from gajim.common.contact_model import ContactIdentity
from gajim.common.i18n import _
from gajim.common.modules.contacts import GroupchatParticipant
from gajim.common.storage.archive.models import Occupant

from gajim.gtk.util.classes import SignalManager
from gajim.gtk.window import GajimAppWindow


def _set_avatar(user: ContactIdentity, avatar: Adw.Avatar, scale: int) -> None:
    avatar.set_text(user.nick or str(user.jid))
    source = user.avatar_source
    paintable = None
    if isinstance(source, GroupchatParticipant):
        paintable = source.get_avatar(AvatarSize.ROSTER, scale, add_show=False)
    elif isinstance(source, Occupant):
        paintable = app.app.avatar_storage.get_occupant_texture(
            source.remote.jid, source, AvatarSize.ROSTER, scale
        )
    avatar.set_custom_image(paintable)


class SearchUserListItem(GObject.Object):
    text = GObject.Property(type=str)

    def __init__(self, user: ContactIdentity, *, show_separator: bool = False) -> None:
        GObject.Object.__init__(self, text=user.search_text)
        self.user = user
        self.show_separator = show_separator


class _UserRow(Gtk.Box, SignalManager):
    def __init__(
        self,
        toggle: Callable[[ContactIdentity], None],
        click: Callable[[ContactIdentity, int], None] | None,
    ) -> None:
        Gtk.Box.__init__(self, orientation=Gtk.Orientation.VERTICAL)
        SignalManager.__init__(self)
        self._toggle = toggle
        self._click = click
        self._user: ContactIdentity | None = None
        self._button = Gtk.Button()
        self._connect(self._button, "clicked", self._on_clicked)
        self._avatar = Adw.Avatar(size=AvatarSize.ROSTER, show_initials=True)
        self._label = Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.END)
        content = Gtk.Box(spacing=6)
        content.append(self._button)
        content.append(self._avatar)
        content.append(self._label)
        self.append(content)
        self._gesture = None
        if click is not None:
            self._gesture = Gtk.GestureClick(
                button=Gdk.BUTTON_PRIMARY,
                propagation_phase=Gtk.PropagationPhase.CAPTURE,
            )
            self._connect(self._gesture, "pressed", self._on_pressed)
            self._connect(self._gesture, "released", self._on_released, content)
            content.add_controller(self._gesture)
        self._separator = Gtk.Separator(margin_top=6, margin_bottom=6, visible=False)
        self.append(self._separator)

    def bind(self, user: ContactIdentity, selected: bool, show_separator: bool) -> None:
        if self._gesture is not None and self._user != user:
            self._gesture.reset()
        self._user = user
        self._label.set_text(user.display_name)
        self._label.set_tooltip_text(user.display_name)
        _set_avatar(user, self._avatar, self.get_scale_factor())
        self._set_selected(selected)
        self._separator.set_visible(show_separator)

    def _set_selected(self, selected: bool) -> None:
        if selected:
            self._button.set_icon_name("lucide-minus-symbolic")
            self._button.set_tooltip_text(_("Remove User"))
        else:
            self._button.set_icon_name("lucide-plus-symbolic")
            self._button.set_tooltip_text(_("Select User"))

    def _on_clicked(self, _button: Gtk.Button) -> None:
        assert self._user is not None
        self._toggle(self._user)

    def _on_pressed(
        self, gesture: Gtk.GestureClick, n_press: int, _x: float, _y: float
    ) -> None:
        gesture.set_state(Gtk.EventSequenceState.CLAIMED)
        if n_press == 2:
            assert self._user is not None and self._click is not None
            self._click(self._user, n_press)

    def _on_released(
        self,
        _gesture: Gtk.GestureClick,
        n_press: int,
        x: float,
        y: float,
        content: Gtk.Box,
    ) -> None:
        if n_press == 1 and content.contains(x, y):
            assert self._user is not None and self._click is not None
            self._click(self._user, n_press)

    def run_destroy(self) -> None:
        self._disconnect_all()


class SearchUserListView(Gtk.ListView, SignalManager):
    def __init__(
        self,
        model: Gio.ListModel,
        toggle: Callable[[ContactIdentity], None],
        is_selected: Callable[[ContactIdentity], bool] | None = None,
        *,
        click: Callable[[ContactIdentity, int], None] | None = None,
    ) -> None:
        Gtk.ListView.__init__(self)
        SignalManager.__init__(self)
        self._toggle: Callable[[ContactIdentity], None] | None = toggle
        self._is_selected = is_selected
        self._click = click
        self._rows: dict[Gtk.ListItem, _UserRow] = {}

        factory = Gtk.SignalListItemFactory()
        self._connect(factory, "setup", self._on_setup)
        self._connect(factory, "bind", self._on_bind)
        self._connect(factory, "teardown", self._on_teardown)
        self.set_factory(factory)
        self.set_model(Gtk.NoSelection(model=model))

    def _on_setup(
        self, _factory: Gtk.SignalListItemFactory, item: Gtk.ListItem
    ) -> None:
        toggle = self._toggle
        assert toggle is not None
        row = _UserRow(toggle, self._click)
        self._rows[item] = row
        item.set_child(row)

    def _on_bind(self, _factory: Gtk.SignalListItemFactory, item: Gtk.ListItem) -> None:
        entry = item.get_item()
        assert isinstance(entry, SearchUserListItem)
        selected = self._is_selected is None or self._is_selected(entry.user)
        self._rows[item].bind(entry.user, selected, entry.show_separator)

    def _on_teardown(
        self, _factory: Gtk.SignalListItemFactory, item: Gtk.ListItem
    ) -> None:
        row = self._rows.pop(item, None)
        if row is not None:
            row.run_destroy()

    def run_destroy(self) -> None:
        self.set_model(None)
        self.set_factory(None)
        self._disconnect_all()
        for row in self._rows.values():
            row.run_destroy()
        self._rows.clear()
        self._toggle = None
        self._is_selected = None
        self._click = None
        app.check_finalize(self)


class SearchUserFilterWindow(GajimAppWindow):
    def __init__(
        self,
        users: set[ContactIdentity],
        selected: set[ContactIdentity],
        callback: Callable[[set[ContactIdentity] | None], None],
        parent: Gtk.Window,
    ) -> None:
        GajimAppWindow.__init__(
            self,
            name="SearchUserFilterWindow",
            title=_("Select Users"),
            default_width=480,
            default_height=480,
            transient_for=parent,
            modal=True,
            header_bar=True,
        )
        available = users | (selected - users)
        self._selected = {user for user in available if user in selected}
        self._accepted = False
        self._callback = callback
        self._pending_clicks: dict[ContactIdentity, int] = {}

        items = Gio.ListStore(item_type=SearchUserListItem)
        items.splice(
            0,
            0,
            [
                SearchUserListItem(user)
                for user in sorted(available, key=ContactIdentity.sort_key)
            ],
        )
        expression = Gtk.PropertyExpression.new(SearchUserListItem, None, "text")
        self._filter = Gtk.StringFilter(expression=expression, ignore_case=True)
        self._unselected_filter = Gtk.CustomFilter.new(self._is_unselected)
        filters = Gtk.EveryFilter()
        filters.append(self._filter)
        filters.append(self._unselected_filter)
        filtered = Gtk.FilterListModel(model=items, filter=filters)

        self._selected_items = Gio.ListStore(item_type=SearchUserListItem)
        self._refresh_selected_items()
        # GListStore accepts the GListModel interface as an item type.
        sections = Gio.ListStore(item_type=cast(type[GObject.Object], Gio.ListModel))
        sections.append(self._selected_items)
        sections.append(filtered)
        results = Gtk.FlattenListModel(model=sections)

        self._view = SearchUserListView(
            results,
            self._toggle_user,
            self._selected.__contains__,
            click=self._on_user_click,
        )
        self._results = Gtk.Stack(vexpand=True)
        self._results.add_named(
            Gtk.ScrolledWindow(
                hscrollbar_policy=Gtk.PolicyType.NEVER, child=self._view
            ),
            "users",
        )
        self._results.add_named(Gtk.Label(label=_("No Users Found")), "empty")
        self._connect(results, "items-changed", self._on_results_changed)
        self._on_results_changed(results)

        search = Gtk.SearchEntry(placeholder_text=_("Search nicknames and JIDs…"))
        self._connect(search, "search-changed", self._on_search_changed)

        cancel = Gtk.Button.new_with_mnemonic(_("_Cancel"))
        accept = Gtk.Button.new_with_mnemonic(_("_OK"))
        accept.add_css_class("suggested-action")
        self._connect(cancel, "clicked", self._on_cancel)
        self._connect(accept, "clicked", self._accept)
        actions = Gtk.Box(spacing=6, halign=Gtk.Align.END)
        actions.append(cancel)
        actions.append(accept)

        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        content.add_css_class("p-12")
        content.append(search)
        content.append(self._results)
        content.append(actions)
        self.set_child(content)
        self.set_focus(search)

    def _is_unselected(self, entry: GObject.Object) -> bool:
        assert isinstance(entry, SearchUserListItem)
        return entry.user not in self._selected

    def _refresh_selected_items(self) -> None:
        selected = sorted(self._selected, key=ContactIdentity.sort_key)
        self._selected_items.splice(
            0,
            self._selected_items.get_n_items(),
            [
                SearchUserListItem(user, show_separator=index == len(selected) - 1)
                for index, user in enumerate(selected)
            ],
        )

    def _toggle_user(self, user: ContactIdentity) -> None:
        if user in self._selected:
            self._selected.remove(user)
            self._refresh_selected_items()
            self._unselected_filter.changed(Gtk.FilterChange.LESS_STRICT)
        else:
            self._selected.add(user)
            self._unselected_filter.changed(Gtk.FilterChange.MORE_STRICT)
            self._refresh_selected_items()

    def _on_user_click(self, user: ContactIdentity, n_press: int) -> None:
        source_id = self._pending_clicks.pop(user, None)
        if source_id is not None:
            GLib.source_remove(source_id)
        if n_press == 2:
            self._selected.add(user)
            self._accept()
            return

        delay = self.get_settings().get_property("gtk-double-click-time")
        self._pending_clicks[user] = GLib.timeout_add(
            delay, self._on_single_click, user
        )

    def _on_single_click(self, user: ContactIdentity) -> bool:
        self._pending_clicks.pop(user)
        self._toggle_user(user)
        return GLib.SOURCE_REMOVE

    def _on_results_changed(self, model: Gio.ListModel, *_args: int) -> None:
        self._results.set_visible_child_name(
            "users" if model.get_n_items() else "empty"
        )

    def _on_search_changed(self, entry: Gtk.SearchEntry) -> None:
        self._filter.set_search(entry.get_text().strip())

    def _accept(self, _button: Gtk.Button | None = None) -> None:
        self._selected.symmetric_difference_update(self._pending_clicks)
        self._accepted = True
        self.close()

    def _on_cancel(self, _button: Gtk.Button) -> None:
        self.close()

    def _cleanup(self) -> None:
        self.run_destroy()

    def run_destroy(self) -> None:
        for source_id in self._pending_clicks.values():
            GLib.source_remove(source_id)
        self._pending_clicks.clear()
        self._view.run_destroy()
        self._unselected_filter.set_filter_func(None)
        callback = self._callback
        del self._callback
        callback(self._selected if self._accepted else None)
