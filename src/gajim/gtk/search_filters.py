# SPDX-FileCopyrightText: Contributors to Gajim <https://gajim.org/>
#
# SPDX-License-Identifier: GPL-3.0-only

from __future__ import annotations

import datetime as dt
from collections.abc import Callable
from dataclasses import dataclass
from enum import auto
from enum import Enum

from gi.repository import Gio
from gi.repository import GLib
from gi.repository import GObject
from gi.repository import Gtk
from nbxmpp import JID

from gajim.common import app
from gajim.common.contact_model import ContactIdentity
from gajim.common.contact_model import get_search_identities
from gajim.common.i18n import _
from gajim.common.modules.contacts import BareContact
from gajim.common.storage.archive.const import ChatDirection

from gajim.gtk.alert import ConfirmationAlertDialog
from gajim.gtk.search_user_filter import SearchUserFilterWindow
from gajim.gtk.search_user_filter import SearchUserListItem
from gajim.gtk.search_user_filter import SearchUserListView
from gajim.gtk.util.classes import SignalManager
from gajim.gtk.util.misc import convert_py_to_glib_datetime
from gajim.gtk.util.misc import get_ui_string
from gajim.gtk.util.misc import iterate_children
from gajim.gtk.util.misc import iterate_widget_tree
from gajim.gtk.widgets import FilterRow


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


@Gtk.Template(string=get_ui_string("search_filter_pill.ui"))
class FilterPill(Gtk.Button):
    __gtype_name__ = "SearchFilterPill"

    _label: Gtk.Label = Gtk.Template.Child()
    _icon: Gtk.Image = Gtk.Template.Child()
    show_checkmark = GObject.Property(type=bool, default=True)

    def _get_text(self) -> str:
        return self._label.get_text()

    def _set_text(self, value: str) -> None:
        self._label.set_text(value)

    text = GObject.Property(type=str, getter=_get_text, setter=_set_text)

    def set_selected(self, selected: bool) -> None:
        if selected:
            self.set_state_flags(Gtk.StateFlags.CHECKED, False)
        else:
            self.unset_state_flags(Gtk.StateFlags.CHECKED)
        if self.show_checkmark:
            self._icon.set_from_icon_name(
                "lucide-check-symbolic" if selected else "lucide-plus-symbolic"
            )


@Gtk.Template(string=get_ui_string("search_date_filter_row.ui"))
class DateFilterRow(Gtk.Box):
    __gtype_name__ = "SearchDateFilterRow"

    _row: FilterRow = Gtk.Template.Child()
    _heading: Gtk.Label = Gtk.Template.Child()
    value_label: Gtk.Label = Gtk.Template.Child()
    calendar: Gtk.Calendar = Gtk.Template.Child()
    range_error: Gtk.Label = Gtk.Template.Child()
    popover: Gtk.Popover = Gtk.Template.Child()
    picker: Gtk.MenuButton = Gtk.Template.Child()
    previous_day_button: Gtk.Button = Gtk.Template.Child()
    next_day_button: Gtk.Button = Gtk.Template.Child()
    day_selected_handler: int

    def __init__(self) -> None:
        Gtk.Box.__init__(self)
        self.pill: FilterPill
        self.date: dt.datetime | None = None

    def _get_heading(self) -> str:
        return self._heading.get_text()

    def _set_heading(self, value: str) -> None:
        self._heading.set_text(value)

    heading = GObject.Property(type=str, getter=_get_heading, setter=_set_heading)

    def configure(
        self,
        pill: FilterPill,
        button_column: Gtk.SizeGroup,
        range_columns: tuple[Gtk.SizeGroup, Gtk.SizeGroup] | None,
    ) -> None:
        self.pill = pill
        self._row.align_button(button_column)
        if range_columns is not None:
            self.calendar.add_css_class("search-range-calendar")
            labels, values = range_columns
            labels.add_widget(self._heading)
            values.add_widget(self.value_label)

    @property
    def button(self) -> Gtk.Button:
        return self._row.button

    def select_date(self, date: GLib.DateTime) -> None:
        self.date = dt.datetime(*date.get_ymd(), tzinfo=dt.UTC)
        date_format = app.settings.get("date_format")
        self.value_label.set_text(self.date.strftime(date_format))
        self.pill.set_selected(True)
        self.pill.set_sensitive(False)

    def clear(self) -> None:
        self.set_visible(False)
        self.picker.popdown()
        self.date = None
        self.value_label.set_text("—")
        self.pill.set_selected(False)
        self.pill.set_sensitive(True)


@Gtk.Template(string=get_ui_string("search_filters.ui"))
class SearchFilters(Gtk.Expander, SignalManager):
    __gtype_name__ = "SearchFilters"

    __gsignals__ = {
        "filter-changed": (GObject.SignalFlags.RUN_LAST, None, (bool,)),
    }

    _selected_users_scrolled: Gtk.ScrolledWindow = Gtk.Template.Child()
    _active_filter_rows: Gtk.Box = Gtk.Template.Child()
    _when_heading: Gtk.Label = Gtk.Template.Child()
    _from_heading: Gtk.Label = Gtk.Template.Child()
    _date_row: DateFilterRow = Gtk.Template.Child()
    _after_row: DateFilterRow = Gtk.Template.Child()
    _before_row: DateFilterRow = Gtk.Template.Child()
    _date_pill: FilterPill = Gtk.Template.Child()
    _after_pill: FilterPill = Gtk.Template.Child()
    _before_pill: FilterPill = Gtk.Template.Child()
    _user_pill: FilterPill = Gtk.Template.Child()
    _received_pill: FilterPill = Gtk.Template.Child()
    _sent_pill: FilterPill = Gtk.Template.Child()

    def __init__(self) -> None:
        Gtk.Expander.__init__(self)
        SignalManager.__init__(self)

        self._from_filter: FromFilter | None = None
        self._account: str | None = None
        self._jid: JID | None = None
        self._selected_users: set[ContactIdentity] = set()
        self._user_window: SearchUserFilterWindow | None = None

        self._selected_user_items = Gio.ListStore(item_type=SearchUserListItem)
        self._selected_users_view = SearchUserListView(
            self._selected_user_items, self._on_user_removed
        )
        self._selected_users_scrolled.set_child(self._selected_users_view)
        self._connect(
            self._selected_user_items, "items-changed", self._on_selected_users_changed
        )
        self._filter_heading_column = Gtk.SizeGroup(mode=Gtk.SizeGroupMode.HORIZONTAL)
        filter_line_height = Gtk.SizeGroup(mode=Gtk.SizeGroupMode.VERTICAL)
        self._filter_heading_column.add_widget(self._when_heading)
        for widget in (
            self._when_heading,
            self._from_heading,
            self._date_pill,
            self._after_pill,
            self._before_pill,
            self._user_pill,
            self._received_pill,
            self._sent_pill,
        ):
            filter_line_height.add_widget(widget)
        self._date_range_columns = (
            Gtk.SizeGroup(mode=Gtk.SizeGroupMode.HORIZONTAL),
            Gtk.SizeGroup(mode=Gtk.SizeGroupMode.HORIZONTAL),
        )
        self._date_filters: dict[DateFilter, DateFilterRow] = {}
        for kind, pill, row in (
            (DateFilter.DATE, self._date_pill, self._date_row),
            (DateFilter.AFTER, self._after_pill, self._after_row),
            (DateFilter.BEFORE, self._before_pill, self._before_row),
        ):
            self._date_filters[kind] = row
            self._connect_date_filter(kind, pill, row)

        for row in iterate_children(self._active_filter_rows):
            self._connect(
                row, "notify::visible", self._on_filter_row_visibility_changed
            )

        self._from_pills = {
            FromFilter.USER: self._user_pill,
            FromFilter.RECEIVED: self._received_pill,
            FromFilter.SENT: self._sent_pill,
        }
        for kind, pill in self._from_pills.items():
            self._connect(pill, "clicked", self._on_from_pill_clicked, kind)

    def _on_filter_row_visibility_changed(
        self, _row: Gtk.Widget, _param: GObject.ParamSpec
    ) -> None:
        rows = self._active_filter_rows
        rows.set_visible(any(row.get_visible() for row in iterate_children(rows)))

    def _connect_date_filter(
        self, kind: DateFilter, pill: FilterPill, row: DateFilterRow
    ) -> None:
        row.configure(
            pill,
            self._filter_heading_column,
            self._date_range_columns if kind != DateFilter.DATE else None,
        )
        for button, step in ((row.previous_day_button, -1), (row.next_day_button, 1)):
            self._connect(button, "clicked", self._on_shift_date, kind, step)
        self._connect(pill, "clicked", self._on_date_pill_clicked, kind)
        row.day_selected_handler = self._connect(
            row.calendar, "day-selected", self._on_date_selected, kind
        )
        for signal in ("map", "notify::month", "notify::year"):
            self._connect(row.calendar, signal, self._update_date_marks)
            if kind != DateFilter.DATE:
                self._connect(row.calendar, signal, self._update_date_range)
        self._connect(row.popover, "closed", self._on_date_picker_closed, kind)
        self._connect(row.button, "clicked", self._on_date_filter_removed, kind)

    def run_destroy(self) -> None:
        if self._user_window is not None:
            self._user_window.close()
        self._selected_users.clear()
        self._selected_users_view.run_destroy()
        self._selected_user_items.remove_all()
        self._selected_users_scrolled.set_child(None)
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
            self._confirm_replace(
                _("Replace User Filter?"),
                _("Selecting Sent will clear your selected users."),
                self._on_replace_users_confirmed,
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
            self._from_pills[FromFilter.USER].grab_focus()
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
        scrolled = self._selected_users_scrolled
        scrolled.set_policy(
            Gtk.PolicyType.NEVER,
            Gtk.PolicyType.AUTOMATIC if count > 1 else Gtk.PolicyType.NEVER,
        )
        scrolled.set_visible(count > 0)

    def _set_from_filter(
        self, kind: FromFilter | None, *, refresh_results: bool = False
    ) -> None:
        self._from_filter = kind
        for pill_kind, pill in self._from_pills.items():
            pill.set_selected(pill_kind == kind)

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
            self._confirm_replace(
                _("Replace Date Filters?"),
                _(
                    "The current date filters will be cleared before opening the calendar."
                ),
                lambda: self._open_date_filter(kind, conflicts),
            )
            return

        self._open_date_filter(kind, conflicts)

    def _confirm_replace(
        self, title: str, body: str, callback: Callable[[], None]
    ) -> None:
        parent = self.get_root()
        if isinstance(parent, Gtk.Window):
            ConfirmationAlertDialog(
                title,
                body,
                _("_Replace"),
                appearance="destructive",
                callback=callback,
                parent=parent,
            )

    def _open_date_filter(
        self, kind: DateFilter, conflicts: tuple[DateFilter, ...]
    ) -> None:
        selection_changed = False
        for conflict in conflicts:
            date_filter = self._date_filters[conflict]
            selection_changed = selection_changed or date_filter.date is not None
            date_filter.clear()

        date_filter = self._date_filters[kind]
        if not date_filter.get_visible():
            today = GLib.DateTime.new_now_local()
            assert today is not None
            date_filter.calendar.select_day(today)
            date_filter.set_visible(True)
            if kind == DateFilter.DATE:
                date_filter.select_date(today)
                selection_changed = True
        date_filter.picker.popup()

        if selection_changed:
            self._update_state(refresh_results=True)

    def _on_date_selected(self, calendar: Gtk.Calendar, kind: DateFilter) -> None:
        date_filter = self._date_filters[kind]
        if not date_filter.get_visible():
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
        if date_filter.date is None and date_filter.get_visible():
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
        user_pill = self._from_pills[FromFilter.USER]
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
