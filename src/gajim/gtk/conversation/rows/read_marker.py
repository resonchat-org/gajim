# SPDX-FileCopyrightText: Contributors to Gajim <https://gajim.org/>
#
# SPDX-License-Identifier: GPL-3.0-only

from __future__ import annotations

from collections.abc import Callable

from gi.repository import GLib
from gi.repository import Gtk

from gajim.common import app
from gajim.common.i18n import _

READ_MARKER_FADE_MS = 5000


class MarkerOverlay(Gtk.Box):
    def __init__(
        self,
        fade_ms: int,
        on_timeout: Callable[[], None],
        *,
        orientation: Gtk.Orientation = Gtk.Orientation.HORIZONTAL,
        spacing: int = 0,
    ) -> None:
        Gtk.Box.__init__(self, orientation=orientation, spacing=spacing)
        self.add_css_class("conversation-marker")
        self.set_can_target(False)
        self.set_halign(Gtk.Align.FILL)
        self.set_valign(Gtk.Align.START)
        self.set_hexpand(True)
        self.set_margin_start(14)
        self.set_margin_end(12)
        self.after_pk: int = 0
        self.boundary_y: float | None = None
        self._fade_ms = fade_ms
        self._fade_id: int | None = None
        self._on_timeout = on_timeout

    def fade_out(self) -> None:
        self._cancel_fade()
        self.add_css_class("faded")

    def update_fade(self, active: bool) -> None:
        if not active:
            self._cancel_fade()
        elif self._fade_id is None:
            self._fade_id = GLib.timeout_add(self._fade_ms, self._fade)

    def _fade(self) -> bool:
        self._fade_id = None
        self._on_timeout()
        return GLib.SOURCE_REMOVE

    def _cancel_fade(self) -> None:
        if self._fade_id is not None:
            GLib.source_remove(self._fade_id)
            self._fade_id = None

    def run_destroy(self) -> None:
        self._cancel_fade()
        app.check_finalize(self)


class ReadMarkerOverlay(MarkerOverlay):
    """Floating "New" marker, not part of the list layout."""

    __gtype_name__ = "ConversationReadMarkerOverlay"

    def __init__(self, on_timeout: Callable[[], None]) -> None:
        MarkerOverlay.__init__(
            self,
            READ_MARKER_FADE_MS,
            on_timeout,
            orientation=Gtk.Orientation.HORIZONTAL,
            spacing=12,
        )
        self.add_css_class("conversation-read-marker")

        separator = Gtk.Separator(
            orientation=Gtk.Orientation.HORIZONTAL,
            halign=Gtk.Align.FILL,
            valign=Gtk.Align.CENTER,
            hexpand=True,
        )
        separator.add_css_class("conversation-read-marker-separator")
        self.append(separator)

        label = Gtk.Label(
            label=_("New"),
            valign=Gtk.Align.CENTER,
        )
        label.add_css_class("conversation-read-marker-label")
        self.append(label)
