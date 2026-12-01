# SPDX-FileCopyrightText: Contributors to Gajim <https://gajim.org/>
#
# SPDX-License-Identifier: GPL-3.0-only

from typing import cast
from typing import TYPE_CHECKING

from collections.abc import Generator
from concurrent.futures import Future
from contextlib import contextmanager
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import urlparse

import gi
import pytest

gi.require_versions({"Adw": "1", "Gst": "1.0", "Gtk": "4.0"})

from gi.repository import Adw
from gi.repository import Gdk
from gi.repository import GLib
from gi.repository import GObject
from gi.repository import Gst
from gi.repository import Gtk

from gajim.common import app
from gajim.common import configpaths
from gajim.common.gstreamer import MissingGstPluginError
from gajim.common.util.preview import get_image_paths
from gajim.common.util.preview import UrlPreview
from tests.gtk import util

from gajim.gtk.audio_player import AudioPlayer
from gajim.gtk.dropdown import GajimDropDown
from gajim.gtk.preview.preview import PreviewWidget
from gajim.gtk.video_preview import VideoPreview
from gajim.gtk.voice_message_recorder_widget import VoiceMessageRecorderButton
from gajim.gtk.window import GajimAppWindow

if TYPE_CHECKING:
    from gajim.gtk.main import MainWindow

ACCOUNT = "me@example.org"
AUDIO_URL = "https://example.org/attention.wav"
VIDEO_URL = "https://example.org/example.mp4"
ATTACHMENT_ERRORS = {
    "Audio attachment": (AUDIO_URL, "level"),
    "Video attachment": (VIDEO_URL, "H.264 decoder"),
}


class PreviewErrorWindow(GajimAppWindow):
    def __init__(self) -> None:
        GajimAppWindow.__init__(
            self,
            name="",
            title="Preview Error",
            default_width=600,
            default_height=400,
            add_window_padding=True,
            header_bar=True,
        )

        self._box = Gtk.Box(
            halign=Gtk.Align.CENTER,
            valign=Gtk.Align.CENTER,
            orientation=Gtk.Orientation.VERTICAL,
            spacing=12,
        )
        self.set_child(self._box)

        self._preview: Gtk.Widget | None = None
        self.widget_picker: GajimDropDown[str] = GajimDropDown(
            [*ATTACHMENT_ERRORS, "Camera preview", "Voice message recorder"]
        )
        self.widget_picker.connect("notify::selected", self._simulate_error)
        self._box.append(self.widget_picker)

        self.simulate_button = Gtk.Button(label="Simulate Missing GStreamer Component")
        self.simulate_button.connect("clicked", self._simulate_error)
        self._box.append(self.simulate_button)

    def _simulate_error(
        self, _widget: Gtk.Widget, _property: GObject.ParamSpec | None = None
    ) -> None:
        selected = self.widget_picker.get_selected_key()
        assert selected is not None

        if self._preview is not None:
            if isinstance(self._preview, VoiceMessageRecorderButton):
                self._preview.run_destroy()
            self._box.remove(self._preview)

        if selected in ATTACHMENT_ERRORS:
            self._preview = self._create_attachment_preview(
                *ATTACHMENT_ERRORS[selected]
            )
        elif selected == "Camera preview":
            preview = VideoPreview()
            preview.toggle_preview(True)
            self._preview = preview
        else:
            self._preview = self._create_recorder_preview()

        self._box.append(self._preview)

    @staticmethod
    def _create_recorder_preview() -> VoiceMessageRecorderButton:
        make_element = Gst.ElementFactory.make

        def make_without_wavenc(
            factory: str, name: str | None = None
        ) -> Gst.Element | None:
            if factory == "wavenc":
                return None
            return make_element(factory, name)

        with patch.object(Gst.ElementFactory, "make", side_effect=make_without_wavenc):
            return VoiceMessageRecorderButton()

    @staticmethod
    def _create_attachment_preview(uri: str, component: str) -> PreviewWidget:
        result: Future[object] = Future()
        result.set_exception(MissingGstPluginError(component))
        with patch.object(app, "process_pool") as process_pool:
            process_pool.submit.return_value = result
            with patch.object(app, "ftm") as ftm:
                ftm.get_transfer.return_value = None
                return PreviewWidget(ACCOUNT, UrlPreview.from_uri(uri), True, None)

    def _cleanup(self) -> None:
        if isinstance(self._preview, VoiceMessageRecorderButton):
            self._preview.run_destroy()


def _get_attachment_path(uri: str) -> Path:
    path, _ = get_image_paths(
        uri,
        urlparse(uri),
        app.settings.get("preview_size"),
        configpaths.get("DOWNLOADS"),
        configpaths.get("DOWNLOADS_THUMB"),
    )
    return path


@contextmanager
def _preview_error_window(config_root: Path) -> Generator[PreviewErrorWindow]:
    Gst.init()
    Adw.init()
    with (
        patch.object(configpaths, "_paths", configpaths.ConfigPaths()),
        patch.multiple(
            app, settings=app.settings, audio_player=app.audio_player, window=app.window
        ),
    ):
        util.init_settings()
        app.settings.add_account(ACCOUNT)
        app.settings.set("video_input_device", "gajim-test-missing-camera-source")

        configpaths.set_config_root(str(config_root))
        configpaths.init()
        configpaths.create_paths()
        copyfile(
            util.get_gajim_dir() / "data/sounds/attention.wav",
            _get_attachment_path(AUDIO_URL),
        )
        # An MP4 file-type box is enough for MIME detection. Decoding is simulated.
        _get_attachment_path(VIDEO_URL).write_bytes(
            b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom"
        )

        player = AudioPlayer()
        app.audio_player = player
        window = PreviewErrorWindow()
        app.window = cast("MainWindow", window)
        window.present()
        try:
            yield window
        finally:
            if window.get_visible():
                window.close()
            player.destroy()


def test_preview_error(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    if Gdk.Display.get_default() is None:
        pytest.skip("A GTK display is required")

    with _preview_error_window(tmp_path) as window:
        context = GLib.MainContext.default()
        expected_logs = {
            "Video attachment": "Missing GStreamer plugin: H.264 decoder",
            "Camera preview": 'Failed to parse "gajim-test-missing-camera-source"',
            "Voice message recorder": "Missing GStreamer plugin: wavenc",
            "Audio attachment": "Missing GStreamer plugin: level",
        }
        for widget, message in expected_logs.items():
            caplog.clear()
            window.widget_picker.select_key(widget)
            while message not in caplog.text and context.pending():
                context.iteration(False)
            assert message in caplog.text


def main() -> None:
    with TemporaryDirectory() as config_root, _preview_error_window(Path(config_root)):
        util.run_app()


if __name__ == "__main__":
    main()
