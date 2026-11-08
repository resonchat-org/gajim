# SPDX-FileCopyrightText: Contributors to Gajim <https://gajim.org/>
#
# SPDX-License-Identifier: GPL-3.0-only

from __future__ import annotations

from typing import Any
from typing import cast

from gi.repository import Adw
from gi.repository import GObject
from gi.repository import Gtk
from nbxmpp.modules.dataforms import BooleanField as NBXMPPBooleanField
from nbxmpp.modules.dataforms import DataField
from nbxmpp.modules.dataforms import ListField
from nbxmpp.modules.dataforms import ListMultiField
from nbxmpp.modules.dataforms import SimpleDataForm

from gajim.common import app
from gajim.common.i18n import _

from gajim.gtk.util.classes import SignalManager


class DataFormPage(Adw.PreferencesPage, SignalManager):
    __gsignals__ = {
        "is-valid": (GObject.SignalFlags.RUN_LAST, None, (bool,)),
    }

    def __init__(self, form: SimpleDataForm) -> None:
        Adw.PreferencesPage.__init__(self, hexpand=True, vexpand=True)
        SignalManager.__init__(self)

        self._form = form
        self._title = form.title or ""
        self._group: Adw.PreferencesGroup | None = None
        self._group_has_rows = False

        if form.instructions:
            self.set_description(form.instructions)
            self.set_description_centered(False)

        for field in form.iter_fields():
            if field.type_ == "hidden":
                continue
            if field.type_ == "fixed":
                self._add_fixed(cast(str, field.value))
                continue

            row = self._make_row(field)
            if row is None:
                continue
            self._add_row(row)

        self._original_hash = hash(str(form))
        self._emit_valid()

    def run_destroy(self) -> None:
        self._disconnect_all()
        app.check_finalize(self)

    def get_submit_form(self) -> SimpleDataForm:
        self._form.type_ = "submit"
        return self._form

    def was_modified(self) -> bool:
        return self._original_hash != hash(str(self._form))

    def reset_form_hash(self) -> None:
        self._original_hash = hash(str(self._form))

    def _add_fixed(self, text: str) -> None:
        if self._group_has_rows:
            self._group = None
            self._group_has_rows = False

        group = self._current_group()
        if len(text) < 40:
            group.set_title(text)
        elif not group.get_description():
            group.set_description(text)

    def _current_group(self) -> Adw.PreferencesGroup:
        if self._group is None:
            self._group = Adw.PreferencesGroup(title=self._title)
            self._title = ""
            self.add(self._group)
        return self._group

    def _add_row(self, row: Gtk.Widget) -> None:
        self._current_group().add(row)
        self._group_has_rows = True

    def _make_row(self, field: DataField) -> Gtk.Widget | None:
        label = field.label or ""
        description = field.description
        type_ = field.type_

        if type_ == "boolean":
            row = Adw.SwitchRow(
                title=label,
                subtitle=description,
                active=bool(field.value),
                use_markup=False,
            )
            self._connect(
                row, "notify::active", self._on_switch, cast(NBXMPPBooleanField, field)
            )
            return row

        if type_ in ("text-single", "jid-single", "text-private"):
            row_cls = Adw.PasswordEntryRow if type_ == "text-private" else Adw.EntryRow
            row = row_cls(title=label, text=field.value, show_apply_button=False)
            row.set_tooltip_text(description)
            self._connect(row, "notify::text", self._on_entry, field)
            return row

        if type_ == "list-single":
            return self._make_combo(field, label, description)

        if type_ == "list-multi":
            return self._make_multi(field, label, description)

        if type_ == "jid-multi":
            return self._make_jid_multi(field, label, description)

        if type_ == "text-multi":
            return self._make_text_multi(field, label, description)

        return None

    def _make_combo(
        self, field: DataField, label: str, description: str
    ) -> Adw.ComboRow:
        list_field = cast(ListField, field)
        values: list[str] = []
        labels: list[str] = []
        for value, option_label in list_field.iter_options():
            values.append(value)
            labels.append(option_label or value)

        if not field.value and values:
            field.value = values[0]
        elif field.value not in values:
            values.insert(0, field.value)
            labels.insert(0, field.value)

        row = Adw.ComboRow(
            title=label,
            subtitle=description,
            model=Gtk.StringList.new(labels),
            use_markup=False,
        )
        row.set_selected(values.index(field.value))
        self._connect(row, "notify::selected", self._on_combo, field, values)
        return row

    def _make_multi(
        self, field: DataField, label: str, description: str
    ) -> Adw.ExpanderRow:
        multi_field = cast(ListMultiField, field)
        row = Adw.ExpanderRow(
            title=label, subtitle=description, use_markup=False, expanded=True
        )
        selected = set(multi_field.values)
        for value, option_label in multi_field.iter_options():
            switch = Adw.SwitchRow(
                title=option_label or value,
                active=value in selected,
                use_markup=False,
            )
            self._connect(switch, "notify::active", self._on_multi, multi_field, value)
            row.add_row(switch)
        return row

    def _make_jid_multi(
        self, field: DataField, label: str, description: str
    ) -> Adw.ExpanderRow:
        field = cast(ListMultiField, field)
        row = Adw.ExpanderRow(
            title=label, subtitle=description, use_markup=False, expanded=True
        )
        entries: list[Adw.EntryRow] = []
        add_row = Adw.ActionRow(title=_("Add Address"))
        button = Gtk.Button(
            icon_name="lucide-plus-symbolic",
            valign=Gtk.Align.CENTER,
        )
        add_row.add_suffix(button)
        add_row.set_activatable_widget(button)

        def add_entry(text: str) -> None:
            entry = Adw.EntryRow(title=_("Address"), text=text, show_apply_button=False)
            remove = Gtk.Button(
                icon_name="lucide-minus-symbolic",
                valign=Gtk.Align.CENTER,
            )
            entry.add_suffix(remove)
            self._connect(entry, "notify::text", self._on_jids_changed, field, entries)
            self._connect(
                remove, "clicked", self._on_remove_jid, row, entry, entries, field
            )
            row.add_row(entry)
            entries.append(entry)

        for value in field.values:
            add_entry(value)
        row.add_row(add_row)
        self._connect(button, "clicked", self._on_add_jid, add_entry, row, add_row)
        return row

    def _make_text_multi(
        self, field: DataField, label: str, description: str
    ) -> Adw.ExpanderRow:
        row = Adw.ExpanderRow(
            title=label, subtitle=description, use_markup=False, expanded=True
        )
        text = Gtk.TextView(
            wrap_mode=Gtk.WrapMode.WORD_CHAR,
            hexpand=True,
            left_margin=12,
            right_margin=12,
            top_margin=6,
            bottom_margin=6,
        )
        text.get_buffer().set_text(field.value)
        scrolled = Gtk.ScrolledWindow(
            child=text,
            min_content_height=100,
            hscrollbar_policy=Gtk.PolicyType.NEVER,
            vscrollbar_policy=Gtk.PolicyType.AUTOMATIC,
        )
        holder = Gtk.ListBoxRow(child=scrolled, selectable=False, activatable=False)
        self._connect(text.get_buffer(), "changed", self._on_text_multi, field)
        row.add_row(holder)
        return row

    def _on_switch(
        self,
        switch: Adw.SwitchRow,
        _param: GObject.ParamSpec,
        field: NBXMPPBooleanField,
    ) -> None:
        field.value = switch.get_active()
        self._emit_valid()

    def _on_entry(
        self, entry: Adw.EntryRow, _param: GObject.ParamSpec, field: DataField
    ) -> None:
        field.value = entry.get_text()
        self._emit_valid()

    def _on_combo(
        self,
        combo: Adw.ComboRow,
        _param: GObject.ParamSpec,
        field: DataField,
        values: list[str],
    ) -> None:
        selected = combo.get_selected()
        if selected < len(values):
            field.value = values[selected]
        self._emit_valid()

    def _on_multi(
        self,
        switch: Adw.SwitchRow,
        _param: GObject.ParamSpec,
        field: ListMultiField,
        value: str,
    ) -> None:
        values = [item for item in field.values if item != value]
        if switch.get_active():
            values.append(value)
        field.values = values
        self._emit_valid()

    def _on_add_jid(
        self,
        _button: Gtk.Button,
        add_entry: Any,
        row: Adw.ExpanderRow,
        add_row: Adw.ActionRow,
    ) -> None:
        row.remove(add_row)
        add_entry("")
        row.add_row(add_row)

    def _on_remove_jid(
        self,
        button: Gtk.Button,
        row: Adw.ExpanderRow,
        entry: Adw.EntryRow,
        entries: list[Adw.EntryRow],
        field: ListMultiField,
    ) -> None:
        self._disconnect_object(button)
        self._disconnect_object(entry)
        row.remove(entry)
        entries.remove(entry)
        self._on_jids_changed(entry, None, field, entries)

    def _on_jids_changed(
        self,
        _entry: Adw.EntryRow,
        _param: GObject.ParamSpec | None,
        field: ListMultiField,
        entries: list[Adw.EntryRow],
    ) -> None:
        field.values = [
            entry.get_text().strip() for entry in entries if entry.get_text().strip()
        ]
        self._emit_valid()

    def _on_text_multi(self, buffer: Gtk.TextBuffer, field: DataField) -> None:
        field.value = buffer.get_text(
            buffer.get_start_iter(), buffer.get_end_iter(), False
        )
        self._emit_valid()

    def _emit_valid(self) -> None:
        self.emit("is-valid", self._form.is_valid())
