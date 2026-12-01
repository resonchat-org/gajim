# SPDX-FileCopyrightText: Contributors to Gajim <https://gajim.org/>
#
# SPDX-License-Identifier: GPL-3.0-only

from __future__ import annotations

import logging

import gi

gi.require_version("Gst", "1.0")

from gi.repository import Gst

try:
    gi.require_version("GstPbutils", "1.0")
    from gi.repository import GstPbutils
except (ImportError, ValueError):
    GstPbutils = None

log = logging.getLogger("gajim.common.gstreamer")


class MissingGstPluginError(RuntimeError):
    """Description of a missing or unloadable GStreamer component."""


class GstChecks:
    """Collect missing-plugin diagnostics for one pipeline and media item."""

    def __init__(self) -> None:
        self._missing_plugins: list[str] = []

    @staticmethod
    def make_required_element(factory: str, name: str | None = None) -> Gst.Element:
        element = Gst.ElementFactory.make(factory, name)
        if element is None:
            raise MissingGstPluginError(factory)
        return element

    def reset(self) -> None:
        self._missing_plugins.clear()

    def record_missing_plugin(self, message: Gst.Message) -> bool:
        if GstPbutils is None or not GstPbutils.is_missing_plugin_message(message):
            return False

        description = GstPbutils.missing_plugin_message_get_description(message)
        if description and description not in self._missing_plugins:
            log.debug("Missing GStreamer plugin: %s", description)
            self._missing_plugins.append(description)
        return True

    def get_missing_plugin_error(
        self, message: Gst.Message | None = None
    ) -> MissingGstPluginError | None:
        if message is not None:
            error, _debug = message.parse_error()
            if not (
                error.matches(Gst.CoreError.quark(), Gst.CoreError.MISSING_PLUGIN)
                or error.matches(
                    Gst.StreamError.quark(), Gst.StreamError.CODEC_NOT_FOUND
                )
            ):
                return None
            if not self._missing_plugins:
                return MissingGstPluginError(error.message)

        if self._missing_plugins:
            return MissingGstPluginError(", ".join(self._missing_plugins))
        return None
