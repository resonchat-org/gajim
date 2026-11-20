# SPDX-FileCopyrightText: Contributors to Gajim <https://gajim.org/>
#
# SPDX-License-Identifier: GPL-3.0-only

from __future__ import annotations

from typing import TYPE_CHECKING

from gi.repository import Gtk

from gajim.common.helpers import idle_add_once

from gajim.gtk.conversation.rows.read_marker import MarkerOverlay
from gajim.gtk.conversation.rows.read_marker import ReadMarkerOverlay

if TYPE_CHECKING:
    from gajim.gtk.conversation.view import ConversationView


class ConversationMarkers(Gtk.Overlay):
    """Floats the read marker over the message list."""

    __gtype_name__ = "ConversationMarkers"

    def __init__(self, view: ConversationView, list_box: Gtk.ListBox) -> None:
        Gtk.Overlay.__init__(self)
        self.set_child(list_box)

        self._view = view
        self._list_box = list_box

        self._read_marker: ReadMarkerOverlay | None = None
        self._faded_markers: list[MarkerOverlay] = []
        self._unseen_read_marker_pk: int | None = None
        self._unseen_boundary_y: float | None = None

    def reset(self) -> None:
        self._unseen_read_marker_pk = None
        self._unseen_boundary_y = None
        for marker in (self._read_marker, *self._faded_markers):
            self._remove(marker)

    def has_read_marker(self) -> bool:
        return self._read_marker is not None

    def has_unseen_read_marker(self) -> bool:
        return self._unseen_read_marker_pk is not None

    def show_read_marker(self, after_pk: int) -> None:
        self._remove(self._read_marker)
        marker = ReadMarkerOverlay(self.dismiss_read_marker)
        self._add(marker, after_pk)
        self._read_marker = marker
        self._unseen_read_marker_pk = after_pk
        self._unseen_boundary_y = None

    def dismiss_read_marker(self) -> None:
        marker = self._read_marker
        if marker is None:
            return

        self._read_marker = None
        self._fade_out(marker)

    def _fade_out(self, marker: MarkerOverlay) -> None:
        for faded in list(self._faded_markers):
            self._remove(faded)

        self._faded_markers.append(marker)
        marker.fade_out()

    def pause_fades(self) -> None:
        if self._read_marker is not None:
            self._read_marker.update_fade(False)

    def update_layout(self) -> None:
        self._layout_marker(self._read_marker)

        pk = self._unseen_read_marker_pk
        if pk is not None:
            marker = self._read_marker
            if marker is not None and marker.after_pk == pk:
                self._unseen_boundary_y = marker.boundary_y
            else:
                self._unseen_boundary_y = self._get_boundary(pk)

        self.update_visibility()

    def update_visibility(self) -> None:
        self._update_fade(self._read_marker)
        self._update_unseen_read_marker()

    def _add(self, marker: MarkerOverlay, after_pk: int) -> None:
        marker.after_pk = after_pk
        self.add_overlay(marker)
        self.set_measure_overlay(marker, False)
        idle_add_once(self.update_layout)

    def _remove(self, marker: MarkerOverlay | None) -> None:
        if marker is None:
            return

        if self._read_marker is marker:
            self._read_marker = None
        if marker in self._faded_markers:
            self._faded_markers.remove(marker)

        marker.run_destroy()
        if marker.get_parent() is self:
            self.remove_overlay(marker)

    def _layout_marker(self, marker: MarkerOverlay | None) -> None:
        if marker is None:
            return

        marker.boundary_y = self._get_boundary(marker.after_pk)
        if marker.boundary_y is None:
            marker.set_visible(False)
            return

        marker.set_visible(True)
        marker_height = marker.get_height()
        if marker_height <= 0:
            _min_h, marker_height, _, _ = marker.measure(Gtk.Orientation.VERTICAL, -1)
        marker.set_margin_top(max(0, int(marker.boundary_y - marker_height / 2)))

    def _update_fade(self, marker: MarkerOverlay | None) -> None:
        if marker is None:
            return

        if marker.boundary_y is None:
            marker.update_fade(False)
            return

        geometry = self._view.get_content_point_geometry(marker.boundary_y)
        marker.update_fade(self._view.is_view_active() and geometry.is_visible)

    def _get_boundary(self, after_pk: int) -> float | None:
        reference = self._view.get_message_row_by_pk(after_pk)
        if reference is None or not reference.get_mapped():
            return None

        ref_content = reference.get_child() or reference
        top_y: float | None = None
        bottom = ref_content.translate_coordinates(self, 0, ref_content.get_height())
        if bottom is None:
            return None

        next_row = self._list_box.get_row_at_index(reference.get_index() + 1)
        if next_row is not None and next_row.get_mapped():
            next_content = next_row.get_child() or next_row
            top = next_content.translate_coordinates(self, 0, 0)
            if top is not None:
                top_y = top[1]

        return (bottom[1] + top_y) / 2 if top_y is not None else bottom[1]

    def _update_unseen_read_marker(self) -> None:
        if self._unseen_read_marker_pk is None or self._unseen_boundary_y is None:
            return

        if not self._view.get_content_point_geometry(self._unseen_boundary_y).is_below:
            self._unseen_read_marker_pk = None
            self._unseen_boundary_y = None
