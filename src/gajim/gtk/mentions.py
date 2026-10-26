# SPDX-FileCopyrightText: Contributors to Gajim <https://gajim.org/>
#
# SPDX-License-Identifier: GPL-3.0-only

import dataclasses
import weakref
from collections.abc import Callable

from gi.repository import Gtk
from gi.repository import Pango
from nbxmpp.namespaces import Namespace
from nbxmpp.structs import Mention

from gajim.common.i18n import _
from gajim.common.mentions import MentionDocument
from gajim.common.modules.contacts import GroupchatContact
from gajim.common.types import ChatContactT
from gajim.common.util.user_strings import get_uf_affiliation
from gajim.common.util.user_strings import get_uf_role


def _get_group_label(mention: Mention) -> str:
    group = mention.group or ""
    prefix = Namespace.MENTIONS + "#"
    if not group.startswith(prefix):
        return _("Unknown Group")
    group = group.removeprefix(prefix)
    if group == "channel":
        return (
            _("Active Participants")
            if mention.active
            else _("Everyone in the Group Chat")
        )
    if group in {"moderators", "participants", "visitors"}:
        return get_uf_role(group[:-1], plural=True)
    if group in {"owner", "admin", "member"}:
        return get_uf_affiliation(group, plural=True)
    if group == "none":
        return _("Unaffiliated Participants")
    if group == "server":
        return _("Users on Server")
    if group == "hats":
        return _("Participants with Hat")
    return _("Unknown Group")


class MentionsButton(Gtk.MenuButton):
    """Expose targets even when the sender supplied no usable text range."""

    def __init__(
        self, mentions: tuple[Mention, ...], text: str, contact: ChatContactT
    ) -> None:
        Gtk.MenuButton.__init__(
            self,
            icon_name="lucide-at-sign-symbolic",
            tooltip_text=_("Explicit Mentions"),
        )
        self.add_css_class("flat")
        content = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=6,
            margin_top=12,
            margin_bottom=12,
            margin_start=12,
            margin_end=12,
        )
        for mention in mentions:
            target = (
                str(mention.jid)
                if mention.jid is not None
                else (mention.occupant_id or mention.group or "")
            )
            label = target
            if mention.group is not None:
                # Sender-chosen text must not disguise a group's actual audience.
                label = _get_group_label(mention)
                if mention.uri is not None:
                    label += " (" + mention.uri.removeprefix("xmpp:") + ")"
                    target += "\n" + mention.uri
            elif mention.begin is not None and mention.end is not None:
                label = text[mention.begin : mention.end] or target
            elif (
                isinstance(contact, GroupchatContact)
                and mention.occupant_id is not None
            ):
                participant = contact.get_occupant(mention.occupant_id)
                if participant is not None:
                    label = participant.name
            modifiers: list[str] = []
            if mention.noping:
                modifiers.append(_("Without Notification"))
            if mention.active and mention.group != Namespace.MENTIONS + "#channel":
                modifiers.append(_("Active Participants Only"))
            if mention.unknown_modifiers:
                modifiers.append(_("Unsupported Modifier"))
            if modifiers:
                label += " (" + ", ".join(modifiers) + ")"
            content.append(
                Gtk.Label(
                    label=label,
                    tooltip_text=target,
                    selectable=True,
                    xalign=0,
                    wrap=True,
                    max_width_chars=60,
                )
            )
        scroll = Gtk.ScrolledWindow(
            child=content,
            max_content_height=300,
            propagate_natural_height=True,
            propagate_natural_width=True,
            hscrollbar_policy=Gtk.PolicyType.NEVER,
        )
        self.set_popover(Gtk.Popover(child=scroll))


class MentionBuffer:
    def __init__(
        self, buffer: Gtk.TextBuffer, changed: Callable[[], None] | None = None
    ) -> None:
        self._buffer = weakref.proxy(buffer)
        self._changed = changed
        self._document = MentionDocument(buffer.get_text(*buffer.get_bounds(), True))
        self._restoring = False
        self._tag = buffer.create_tag(
            "explicit-mention",
            weight=Pango.Weight.BOLD,
            underline=Pango.Underline.SINGLE,
        )
        self._handlers = [
            buffer.connect("insert-text", self._on_insert),
            buffer.connect("delete-range", self._on_delete),
            buffer.connect_after("changed", self._on_changed),
            buffer.connect("undo", self._before_restore),
            buffer.connect_after("undo", self._after_undo),
            buffer.connect("redo", self._before_restore),
            buffer.connect_after("redo", self._after_redo),
        ]

    def get_mentions(self) -> tuple[Mention, ...]:
        return self._document.mentions

    def set_mentions(self, mentions: tuple[Mention, ...]) -> None:
        self._document.set_mentions(mentions)
        self._paint()

    def remove_all(self) -> None:
        if self.get_mentions():
            self._document.annotate(())
            self._paint()

    def change_at_cursor(self, *, remove: bool = False) -> None:
        offset = self._buffer.get_iter_at_mark(self._buffer.get_insert()).get_offset()
        mentions: list[Mention] = []
        for mention in self.get_mentions():
            if (
                mention.begin is not None
                and mention.end is not None
                and mention.begin <= offset <= mention.end
            ):
                if not remove:
                    mentions.append(
                        dataclasses.replace(mention, noping=not mention.noping)
                    )
            else:
                mentions.append(mention)
        if tuple(mentions) != self.get_mentions():
            self._document.annotate(tuple(mentions))
            self._paint()

    def restore_annotation(self, *, redo: bool) -> bool:
        restored = self._document.restore_annotation(redo=redo)
        if restored:
            self._paint()
        return restored

    def can_restore_annotation(self, *, redo: bool) -> bool:
        return self._document.can_restore_annotation(redo=redo)

    def _on_insert(
        self, _buffer: Gtk.TextBuffer, location: Gtk.TextIter, text: str, _length: int
    ) -> None:
        if not self._restoring:
            offset = location.get_offset()
            self._document.replace(offset, offset, text)

    def _on_delete(
        self, _buffer: Gtk.TextBuffer, start: Gtk.TextIter, end: Gtk.TextIter
    ) -> None:
        if not self._restoring:
            self._document.replace(start.get_offset(), end.get_offset(), "")

    def _on_changed(self, _buffer: Gtk.TextBuffer) -> None:
        if not self._restoring:
            self._paint()

    def _before_restore(self, _buffer: Gtk.TextBuffer) -> None:
        self._restoring = True

    def _after_undo(self, _buffer: Gtk.TextBuffer) -> None:
        self._restore(redo=False)

    def _after_redo(self, _buffer: Gtk.TextBuffer) -> None:
        self._restore(redo=True)

    def _restore(self, *, redo: bool) -> None:
        text = self._buffer.get_text(*self._buffer.get_bounds(), True)
        self._document.restore(text, redo=redo)
        self._restoring = False
        self._paint()

    def _paint(self) -> None:
        self._buffer.remove_tag(self._tag, *self._buffer.get_bounds())
        for mention in self._document.mentions:
            if mention.begin is not None and mention.end is not None:
                self._buffer.apply_tag(
                    self._tag,
                    self._buffer.get_iter_at_offset(mention.begin),
                    self._buffer.get_iter_at_offset(mention.end),
                )
        if self._changed is not None:
            self._changed()

    def close(self) -> None:
        for handler in self._handlers:
            self._buffer.disconnect(handler)
        self._handlers.clear()
        self._changed = None
