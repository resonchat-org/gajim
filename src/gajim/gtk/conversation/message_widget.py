# SPDX-FileCopyrightText: Contributors to Gajim <https://gajim.org/>
#
# SPDX-License-Identifier: GPL-3.0-only

from __future__ import annotations

import re
from contextlib import ExitStack

from gi.repository import Gdk
from gi.repository import GLib
from gi.repository import Gtk
from gi.repository import Pango

from gajim.common.i18n import _
from gajim.common.styling import ParsingResult
from gajim.common.styling import PlainBlock
from gajim.common.styling import PreBlock
from gajim.common.styling import process
from gajim.common.styling import QuoteBlock

from gajim.gtk.const import MAX_MESSAGE_LENGTH
from gajim.gtk.conversation.code_widget import CodeWidget
from gajim.gtk.conversation.plain_widget import MessageLabel
from gajim.gtk.conversation.plain_widget import PlainWidget
from gajim.gtk.conversation.quote_widget import QuoteWidget
from gajim.gtk.util.classes import SignalManager
from gajim.gtk.util.misc import container_remove_all
from gajim.gtk.util.misc import iterate_children
from gajim.gtk.util.misc import iterate_widget_tree

ContentT = ParsingResult | QuoteBlock
HIGHLIGHT_BACKGROUND = "#f9d96b"
HIGHLIGHT_FOREGROUND = "#241e10"


class MessageWidget(Gtk.Box, SignalManager):
    def __init__(
        self,
        account: str,
        selectable: bool = True,
        *,
        highlight: re.Pattern[str] | None = None,
    ) -> None:
        Gtk.Box.__init__(self, orientation=Gtk.Orientation.VERTICAL)
        SignalManager.__init__(self)

        self._account = account
        self._selectable = selectable
        self._highlight = highlight
        self._highlight_changes: ExitStack | None = None

        self._content: ContentT | None = None
        self._nickname = None
        self._original_text = ""
        self._action_phrase_text = ""

    def do_unroot(self) -> None:
        self._disconnect_all()
        Gtk.Box.do_unroot(self)

    def get_content(self) -> ContentT | None:
        return self._content

    def get_text(self) -> str:
        if self._content is not None:
            return self._original_text
        return self._action_phrase_text

    def set_selectable(self, selectable: bool) -> None:
        for widget in iterate_children(self):
            if isinstance(widget, PlainWidget):
                widget.set_selectable(selectable)

    def set_highlight(self, pattern: re.Pattern[str] | None) -> None:
        if self._highlight == pattern:
            return

        self._clear_highlights()
        self._highlight = pattern
        if pattern is not None:
            self._highlight_matches(pattern)

    def add_with_styling(
        self, text: str, nickname: str | None = None, show_full_text: bool = False
    ) -> None:
        self._original_text = text
        self._nickname = nickname

        text_over_max = len(text) > MAX_MESSAGE_LENGTH and not show_full_text

        if text_over_max:
            text = text[:MAX_MESSAGE_LENGTH]

        if text.startswith("/me ") and nickname is not None:
            self._add_action_phrase(text, nickname)
        else:
            result = process(text)
            self.add_content(result)

        if self._highlight is not None:
            self._highlight_matches(self._highlight)
        if text_over_max:
            self._add_read_more_button()

    def _highlight_matches(self, pattern: re.Pattern[str]) -> None:
        changes = self._highlight_changes = ExitStack()
        background = Pango.Color()
        background.parse(HIGHLIGHT_BACKGROUND)
        foreground = Pango.Color()
        foreground.parse(HIGHLIGHT_FOREGROUND)
        for widget, _parent in iterate_widget_tree(self, only_children=True):
            if isinstance(widget, MessageLabel):
                text = widget.get_text()
                original = widget.get_attributes()
                attributes = (
                    original.copy() if original is not None else Pango.AttrList()
                )
                assert attributes is not None
                end = byte_end = 0
                for match in pattern.finditer(text):
                    byte_start = byte_end + len(text[end : match.start()].encode())
                    byte_end = byte_start + len(match[0].encode())
                    end = match.end()
                    for attribute in (
                        Pango.attr_background_new(
                            background.red, background.green, background.blue
                        ),
                        Pango.attr_foreground_new(
                            foreground.red, foreground.green, foreground.blue
                        ),
                    ):
                        attribute.start_index = byte_start
                        attribute.end_index = byte_end
                        attributes.change(attribute)
                changes.callback(widget.set_attributes, original)
                widget.set_attributes(attributes)
            elif isinstance(widget, Gtk.TextView):
                buffer = widget.get_buffer()
                text = buffer.get_text(*buffer.get_bounds(), False)
                tag = buffer.create_tag(
                    background=HIGHLIGHT_BACKGROUND, foreground=HIGHLIGHT_FOREGROUND
                )
                changes.callback(buffer.get_tag_table().remove, tag)
                for match in pattern.finditer(text):
                    buffer.apply_tag(
                        tag,
                        buffer.get_iter_at_offset(match.start()),
                        buffer.get_iter_at_offset(match.end()),
                    )

    def _clear_highlights(self) -> None:
        if self._highlight_changes is not None:
            self._highlight_changes.close()
            self._highlight_changes = None

    def _add_action_phrase(self, text: str, nickname: str):
        self.clear()
        widget = PlainWidget(self._account, self._selectable)
        widget.add_action_phrase(text, nickname)
        self.append(widget)

        self._action_phrase_text = text.replace("/me", f"* {nickname}", 1)

    def add_content(self, content: ContentT) -> None:
        self.clear()
        self._content = content
        for block in content.blocks:
            if isinstance(block, PlainBlock):
                widget = PlainWidget(self._account, self._selectable)
                widget.add_content(block)
                self.append(widget)
                continue

            if isinstance(block, PreBlock):
                widget = CodeWidget(self._account)
                widget.add_content(block)
                self.append(widget)
                continue

            if isinstance(block, QuoteBlock):
                message_widget = MessageWidget(self._account, self._selectable)
                message_widget.add_content(block)
                widget = QuoteWidget(self._account)
                widget.append(message_widget)
                self.append(widget)
                continue

    def _add_read_more_button(self) -> None:
        link_button = Gtk.LinkButton(label=_("[read more]"), halign=Gtk.Align.START)
        self._connect(link_button, "activate-link", self._on_read_more)
        self.append(link_button)

    def _on_read_more(self, _button: Gtk.LinkButton) -> bool:
        self.set_can_focus(False)
        self.add_with_styling(self._original_text, self._nickname, True)
        GLib.idle_add(self.set_can_focus, True)
        return Gdk.EVENT_STOP

    def clear(self) -> None:
        self._clear_highlights()
        container_remove_all(self)
