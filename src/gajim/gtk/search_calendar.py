# SPDX-FileCopyrightText: Contributors to Gajim <https://gajim.org/>
#
# SPDX-License-Identifier: GPL-3.0-only

from __future__ import annotations

import datetime as dt

from gi.repository import Adw
from gi.repository import Gio
from gi.repository import GLib
from gi.repository import GObject
from gi.repository import Gtk

from gajim.common import app
from gajim.common import types
from gajim.common.helpers import idle_add_once

from gajim.gtk.util.misc import convert_py_to_glib_datetime
from gajim.gtk.util.misc import get_ui_string


class SearchCalendar(Gtk.Calendar):
    __gtype_name__ = "SearchCalendar"

    def __init__(self) -> None:
        Gtk.Calendar.__init__(self)
        self.contact: types.ChatContactT | None = None
        self._first_day: dt.date | None = None
        self._last_day: dt.date | None = None
        self._day_handler = self.connect("day-selected", self._on_day_selected)
        for signal in ("notify::month", "notify::year"):
            self.connect(signal, self._update_marks)

    def prepare(self) -> bool:
        contact = self.contact
        if contact is None:
            return False

        archive = app.storage.archive
        first = archive.get_first_message_ts(contact.account, contact.jid)
        last = archive.get_last_message_ts(contact.account, contact.jid)
        self._first_day = first.astimezone().date() if first else None
        self._last_day = last.astimezone().date() if last else None
        if self._last_day is not None:
            self._select_date(self._last_day)
        self._update_marks(self)
        return first is not None and last is not None

    def jump_to_boundary(self, *, first: bool) -> None:
        day = self._first_day if first else self._last_day
        if day is not None:
            self._select_date(day)

    def step(self, offset: int) -> None:
        day = dt.date(*self.get_date().get_ymd())
        boundary = self._first_day if offset < 0 else self._last_day
        if boundary is None:
            return

        month = None
        days: set[int] = set()
        while day < boundary if offset > 0 else day > boundary:
            day += dt.timedelta(days=offset)
            if month != (day.year, day.month):
                month = (day.year, day.month)
                days = self._get_history_days(*month)
            if day.day in days:
                self._select_date(day)
                return

    def _get_history_days(self, year: int, month: int) -> set[int]:
        contact = self.contact
        if contact is None:
            return set()
        return set(
            app.storage.archive.get_days_containing_messages(
                contact.account, contact.jid, year, month
            )
        )

    def _update_marks(
        self, _calendar: Gtk.Calendar, _param: GObject.ParamSpec | None = None
    ) -> None:
        self.clear_marks()
        year, month, _day = self.get_date().get_ymd()
        for day in self._get_history_days(year, month):
            self.mark_day(day)

    def _on_day_selected(self, _calendar: Gtk.Calendar) -> None:
        control = app.window.get_control()
        if self.contact is not None and control.get_contact() is self.contact:
            control.scroll_to_date(dt.date(*self.get_date().get_ymd()))

    def _select_date(self, day: dt.date) -> None:
        with self.handler_block(self._day_handler):
            self.select_day(convert_py_to_glib_datetime(day))
        self._on_day_selected(self)


@Gtk.Template(string=get_ui_string("search_calendar_dialog.ui"))
class SearchCalendarDialog(Adw.Dialog):
    __gtype_name__ = "SearchCalendarDialog"

    _toolbar: Adw.ToolbarView = Gtk.Template.Child()

    def set_content(self, content: Gtk.Widget | None) -> None:
        self._toolbar.set_content(content)


@Gtk.Template(string=get_ui_string("search_calendar_popover.ui"))
class SearchCalendarPopover(Gtk.Popover):
    __gtype_name__ = "SearchCalendarPopover"

    _history_content: Gtk.Box = Gtk.Template.Child()
    _calendar: SearchCalendar = Gtk.Template.Child()
    _first_day_button: Gtk.Button = Gtk.Template.Child()
    _previous_day_button: Gtk.Button = Gtk.Template.Child()
    _next_day_button: Gtk.Button = Gtk.Template.Child()
    _last_day_button: Gtk.Button = Gtk.Template.Child()

    def __init__(self) -> None:
        Gtk.Popover.__init__(self)
        self._dialog = SearchCalendarDialog()
        self._narrow = False

    def set_contact(self, contact: types.ChatContactT | None) -> None:
        self._dismiss()
        self._calendar.contact = contact

    def set_narrow(self, narrow: bool) -> None:
        self._dismiss()
        self._narrow = narrow
        if narrow:
            self.set_child(None)
            self._dialog.set_content(self._history_content)
        else:
            self._dialog.set_content(None)
            self.set_child(self._history_content)

    def browse_history(
        self, _action: Gio.SimpleAction, _parameter: GLib.Variant | None
    ) -> None:
        idle_add_once(self._present_dialog, self._calendar.contact)

    def _present_dialog(self, contact: types.ChatContactT | None) -> None:
        if not self._narrow or contact is None or contact is not self._calendar.contact:
            return
        window = self.get_root()
        if isinstance(window, Adw.ApplicationWindow):
            self._prepare()
            self._dialog.present(window)
            self._calendar.grab_focus()

    def _dismiss(self) -> None:
        self.popdown()
        window = self.get_root()
        if isinstance(window, Adw.ApplicationWindow) and (
            self._dialog in window.get_dialogs()
        ):
            self._dialog.close()

    def _prepare(self) -> None:
        available = self._calendar.prepare()
        for button in (
            self._first_day_button,
            self._previous_day_button,
            self._next_day_button,
            self._last_day_button,
        ):
            button.set_sensitive(available)

    @Gtk.Template.Callback()
    def _on_show(self, _popover: Gtk.Popover) -> None:
        self._prepare()

    @Gtk.Template.Callback()
    def _on_boundary_clicked(self, button: Gtk.Button) -> None:
        button.grab_focus()
        self._calendar.jump_to_boundary(first=button is self._first_day_button)

    @Gtk.Template.Callback()
    def _on_step_clicked(self, button: Gtk.Button) -> None:
        button.grab_focus()
        self._calendar.step(-1 if button is self._previous_day_button else 1)
