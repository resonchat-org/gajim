# SPDX-FileCopyrightText: Contributors to Gajim <https://gajim.org/>
#
# SPDX-License-Identifier: GPL-3.0-only
from __future__ import annotations

from typing import TYPE_CHECKING

import math
import time
from pathlib import Path

import gi

from gajim.common.gstreamer import GstChecks

try:
    gi.require_version("Gst", "1.0")
    from gi.repository import Gst
except Exception:
    if TYPE_CHECKING:
        from gi.repository import Gst

Gst.init(None)

AUDIO_ANALYSIS_TIMEOUT_SECONDS = 15
AUDIO_BUS_POLL_INTERVAL_MS = 250
MAX_AUDIO_WAVEFORM_SAMPLES = 6_000


def audio_analysis_timed_out(deadline: float, now: float) -> bool:
    return now >= deadline


def waveform_sample_limit_reached(sample_count: int) -> bool:
    return sample_count >= MAX_AUDIO_WAVEFORM_SAMPLES


def extract_audio_properties(
    input_path: Path,
) -> tuple[list[tuple[float, float]], int]:
    checks = GstChecks()
    playbin = checks.make_required_element("playbin")
    audio_sink = Gst.Bin.new("audiosink")
    audioconvert = checks.make_required_element("audioconvert")
    level = checks.make_required_element("level")
    fakesink = checks.make_required_element("fakesink")

    audio_sink.add(audioconvert)
    audio_sink.add(level)
    audio_sink.add(fakesink)

    audioconvert.link(level)
    level.link(fakesink)

    fakesink.set_property("sync", False)

    sink_pad = audioconvert.get_static_pad("sink")
    assert sink_pad is not None
    ghost_pad = Gst.GhostPad.new("sink", sink_pad)
    assert ghost_pad is not None
    audio_sink.add_pad(ghost_pad)

    # 0x02 = GST_PLAY_FLAG_AUDIO — skip video/text decoding
    playbin.set_property("flags", 0x02)
    playbin.set_property("audio-sink", audio_sink)
    playbin.set_property("uri", input_path.as_uri())

    bus = playbin.get_bus()
    if not bus:
        raise Exception(f"\n{__name__}: Could not get GST bus")

    samples: list[tuple[float, float]] = []
    duration = 0
    deadline = time.monotonic() + AUDIO_ANALYSIS_TIMEOUT_SECONDS

    try:
        failed_to_start = (
            playbin.set_state(Gst.State.PLAYING) == Gst.StateChangeReturn.FAILURE
        )
        poll_interval = (
            0 if failed_to_start else AUDIO_BUS_POLL_INTERVAL_MS * Gst.MSECOND
        )
        while True:
            if audio_analysis_timed_out(deadline, time.monotonic()):
                raise TimeoutError("Audio preview analysis timed out")

            msg = bus.timed_pop_filtered(
                poll_interval,
                Gst.MessageType.EOS
                | Gst.MessageType.ERROR
                | Gst.MessageType.DURATION_CHANGED
                | Gst.MessageType.ELEMENT,
            )

            if msg is None:
                if failed_to_start:
                    missing = checks.get_missing_plugin_error()
                    if missing is not None:
                        raise missing
                    raise RuntimeError("Could not start audio preview pipeline")
                continue

            if msg.type == Gst.MessageType.ERROR:
                missing = checks.get_missing_plugin_error(msg)
                if missing is not None:
                    raise missing
                err, debug = msg.parse_error()
                raise Exception(f"\n{__name__}: Error: {err}, debug: {debug}")

            if msg.type == Gst.MessageType.EOS:
                _success, duration = playbin.query_duration(Gst.Format.TIME)
                break

            if msg.type == Gst.MessageType.DURATION_CHANGED:
                _success, duration = playbin.query_duration(Gst.Format.TIME)

            if msg.type == Gst.MessageType.ELEMENT:
                if checks.record_missing_plugin(msg):
                    continue
                structure = msg.get_structure()
                if (
                    structure
                    and structure.get_name() == "level"
                    and structure.has_field("rms")
                ):
                    rms_values = structure.get_value("rms")
                    if rms_values:
                        num_channels = min(2, len(rms_values))
                        if num_channels == 0:
                            samples.append((0.0, 0.0))
                        elif num_channels == 1:
                            lin_val = math.pow(10, rms_values[0] / 10 / 2)
                            samples.append((lin_val, lin_val))
                        else:
                            lin_val1 = math.pow(10, rms_values[0] / 10 / 2)
                            lin_val2 = math.pow(10, rms_values[1] / 10 / 2)
                            samples.append((lin_val1, lin_val2))

                    if waveform_sample_limit_reached(len(samples)):
                        _success, duration = playbin.query_duration(Gst.Format.TIME)
                        break
    finally:
        playbin.set_state(Gst.State.NULL)

    if not samples:
        missing = checks.get_missing_plugin_error()
        if missing is not None:
            raise missing
        raise ValueError("File does not contain a decodable audio stream")

    return samples, duration
