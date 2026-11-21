# SPDX-FileCopyrightText: Contributors to Gajim <https://gajim.org/>
#
# SPDX-License-Identifier: GPL-3.0-only

from __future__ import annotations

from dataclasses import dataclass
from enum import IntEnum

from gi.repository import GLib
from gi.repository import Graphene
from gi.repository import Gtk


class Visibility(IntEnum):
    OUTSIDE = 0
    PARTIAL = 1
    FULL = 2


@dataclass(frozen=True, slots=True)
class ViewportGeometry:
    """Vertical placement relative to the top of the visible area."""

    top: float
    height: float
    viewport_height: float

    @property
    def bottom(self) -> float:
        return self.top + self.height

    @property
    def is_above(self) -> bool:
        return self.bottom <= 0

    @property
    def is_below(self) -> bool:
        return self.top >= self.viewport_height

    @property
    def visibility(self) -> Visibility:
        if self.is_above or self.is_below:
            return Visibility.OUTSIDE

        if self.height <= self.viewport_height:
            if self.top >= 0 and self.bottom <= self.viewport_height:
                return Visibility.FULL
            return Visibility.PARTIAL

        if self.top <= 0 and self.bottom >= self.viewport_height:
            return Visibility.FULL
        return Visibility.PARTIAL

    @property
    def is_visible(self) -> bool:
        return self.visibility != Visibility.OUTSIDE

    def offset_to(self, y: float) -> float:
        """Scroll distance that moves the top to y."""
        return self.top - y

    def offset_to_center(self) -> float:
        """Scroll distance that centers the widget in the visible area."""
        return self.top - (self.viewport_height - self.height) / 2


def get_viewport_geometry(
    widget: Gtk.Widget, scrolled: Gtk.ScrolledWindow
) -> ViewportGeometry | None:
    try:
        success, point = widget.compute_point(scrolled, Graphene.Point.zero())
    except GLib.Error:
        return None

    if not success:
        return None

    page_size = scrolled.get_vadjustment().get_page_size()
    return ViewportGeometry(point.y, widget.get_height(), page_size)


def get_content_point_geometry(
    content_y: float, scrolled: Gtk.ScrolledWindow
) -> ViewportGeometry:
    adjustment = scrolled.get_vadjustment()
    return ViewportGeometry(
        content_y - adjustment.get_value(), 0, adjustment.get_page_size()
    )
