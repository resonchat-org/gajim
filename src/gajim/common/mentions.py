# SPDX-FileCopyrightText: Contributors to Gajim <https://gajim.org/>
#
# SPDX-License-Identifier: GPL-3.0-only

from typing import Any

import dataclasses
from dataclasses import dataclass
from urllib.parse import unquote

from nbxmpp.modules.mentions import MentionPermissions
from nbxmpp.namespaces import Namespace
from nbxmpp.protocol import JID
from nbxmpp.structs import Mention
from nbxmpp.structs import MentionsData


def serialize_mentions(mentions: tuple[Mention, ...]) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for mention in mentions:
        values = {f.name: getattr(mention, f.name) for f in dataclasses.fields(mention)}
        if mention.jid is not None:
            values["jid"] = str(mention.jid)
        values["unknown_modifiers"] = list(mention.unknown_modifiers)
        result.append(values)
    return result


def deserialize_mentions(values: list[dict[str, Any]]) -> tuple[Mention, ...]:
    mentions: list[Mention] = []
    for value in values:
        value = dict(value)
        try:
            if value.get("jid") is not None:
                value["jid"] = JID.from_string(value["jid"])
            value["unknown_modifiers"] = tuple(value.get("unknown_modifiers", ()))
            mentions.append(Mention(**value))
        except (ValueError, TypeError):
            continue
    return tuple(mentions)


@dataclass(frozen=True)
class MentionContext:
    own_jid: JID
    room_jid: JID | None = None
    occupant_jid: JID | None = None
    occupant_id: str | None = None
    role: str | None = None
    affiliation: str | None = None
    hats: frozenset[str] = frozenset()
    active: bool = True


@dataclass(frozen=True)
class MentionDecision:
    addressed: bool = False
    notify: bool = False


@dataclass(frozen=True)
class MentionEdit:
    start: int
    removed: str
    inserted: str
    before: tuple[Mention, ...]
    after: tuple[Mention, ...]


class MentionDocument:
    """Keep annotations in step with text, including coalesced GTK undo actions."""

    def __init__(self, text: str = "") -> None:
        self.text = text
        self.mentions: tuple[Mention, ...] = ()
        self._undo: list[MentionEdit] = []
        self._redo: list[MentionEdit] = []

    def replace(self, start: int, end: int, text: str) -> None:
        before = self.mentions
        delta = len(text) - (end - start)
        retained: list[Mention] = []
        # Clearing/replacing the whole message also clears hidden recipients.
        replacing_all = start == 0 and end == len(self.text) and start != end
        for mention in () if replacing_all else before:
            if mention.begin is None or mention.end is None:
                retained.append(mention)
            elif end <= mention.begin:
                retained.append(mention.shifted(delta))
            elif start >= mention.end:
                retained.append(mention)
            # An edit inside the selected name removes the reference, not the text.
        self.mentions = tuple(retained)
        self._undo.append(
            MentionEdit(start, self.text[start:end], text, before, self.mentions)
        )
        self._redo.clear()
        self.text = self.text[:start] + text + self.text[end:]

    def set_mentions(self, mentions: tuple[Mention, ...]) -> None:
        self.mentions = tuple(
            m for m in mentions if m.end is None or m.end <= len(self.text)
        )
        if self._undo:
            self._undo[-1] = dataclasses.replace(self._undo[-1], after=self.mentions)

    def annotate(self, mentions: tuple[Mention, ...]) -> None:
        before = self.mentions
        self.mentions = mentions
        self._undo.append(MentionEdit(0, "", "", before, mentions))
        self._redo.clear()

    def restore_annotation(self, *, redo: bool) -> bool:
        if not self.can_restore_annotation(redo=redo):
            return False
        source, destination = (
            (self._redo, self._undo) if redo else (self._undo, self._redo)
        )
        edit = source.pop()
        self.mentions = edit.after if redo else edit.before
        destination.append(edit)
        return True

    def can_restore_annotation(self, *, redo: bool) -> bool:
        source = self._redo if redo else self._undo
        return bool(source and not source[-1].removed and not source[-1].inserted)

    def restore(self, text: str, *, redo: bool) -> None:
        source, destination = (
            (self._redo, self._undo) if redo else (self._undo, self._redo)
        )
        while source:
            edit = source.pop()
            old, new = (
                (edit.removed, edit.inserted) if redo else (edit.inserted, edit.removed)
            )
            if self.text[edit.start : edit.start + len(old)] != old:
                break
            self.text = (
                self.text[: edit.start] + new + self.text[edit.start + len(old) :]
            )
            self.mentions = edit.after if redo else edit.before
            destination.append(edit)
            if self.text == text:
                return
        # External buffer changes must never resurrect an annotation on other text.
        self.text = text
        self.mentions = ()
        self._undo.clear()
        self._redo.clear()


def _is_target(mention: Mention, context: MentionContext) -> bool:
    if mention.occupant_id is not None:
        return (
            context.occupant_id is not None
            and mention.occupant_id == context.occupant_id
        )
    if mention.jid is not None:
        if context.room_jid is not None:
            return context.occupant_jid == mention.jid
        return context.own_jid.bare_match(mention.jid)
    if mention.group is None or not mention.group.startswith(Namespace.MENTIONS + "#"):
        return False
    group = mention.group.removeprefix(Namespace.MENTIONS + "#")
    if group == "server":
        return mention.uri == "xmpp:" + context.own_jid.domain
    if mention.uri is not None and group != "hats":
        if not mention.uri.startswith("xmpp:") or context.room_jid is None:
            return False
        try:
            room = JID.from_string(unquote(mention.uri[5:]))
        except ValueError:
            return False
        if room != context.room_jid:
            return False
    if context.room_jid is None:
        return False
    if group == "channel":
        return True
    if group == "hats":
        return mention.uri in context.hats
    if group in {"moderators", "participants", "visitors"}:
        return context.role == group[:-1]
    if group in {"owner", "admin", "member", "none"}:
        return context.affiliation == group
    return False


def resolve_mentions(
    data: MentionsData,
    context: MentionContext,
    *,
    groups: bool = True,
    permissions: MentionPermissions | None = None,
    sender_role: str | None = None,
) -> MentionDecision:
    addressed = notify = False
    for mention in data.mentions:
        if mention.unknown_modifiers or not _is_target(mention, context):
            continue
        addressed = True
        if mention.noping or (mention.active and not context.active):
            continue
        if mention.group is not None and not groups:
            continue
        if permissions is not None:
            if sender_role is None or not permissions.allows(
                mention, sender_role, data.count
            ):
                continue
        notify = True
    return MentionDecision(addressed, notify)


def slice_mentions(
    mentions: tuple[Mention, ...], start: int, end: int
) -> tuple[Mention, ...]:
    return tuple(
        m.shifted(-start)
        for m in mentions
        if m.begin is not None and m.end is not None and start <= m.begin < m.end <= end
    )


def remove_ranges(
    mentions: tuple[Mention, ...], ranges: list[tuple[int, int]]
) -> tuple[Mention, ...]:
    """Map visual ranges through removals without discarding target identities."""
    result: list[Mention] = []
    for mention in mentions:
        for start, end in sorted(ranges, reverse=True):
            if mention.begin is None or mention.end is None:
                break
            if start < mention.end and end > mention.begin:
                mention = mention.without_range()
                break
            if end <= mention.begin:
                mention = mention.shifted(start - end)
        result.append(mention)
    return tuple(result)
