# SPDX-FileCopyrightText: Contributors to Gajim <https://gajim.org/>
#
# SPDX-License-Identifier: GPL-3.0-only

from __future__ import annotations

import locale
from collections.abc import Iterator
from dataclasses import dataclass

from nbxmpp import JID

from gajim.common import app
from gajim.common.client import Client
from gajim.common.i18n import _
from gajim.common.modules.contacts import BareContact
from gajim.common.modules.contacts import GroupchatContact
from gajim.common.modules.contacts import GroupchatParticipant
from gajim.common.storage.archive.models import Occupant


def iter_roster_jids(client: Client) -> Iterator[JID]:
    contacts = client.get_module("Contacts")
    for jid, _item in client.get_module("Roster").iter():
        if not isinstance(contacts.get_contact_if_exists(jid), GroupchatContact):
            yield jid


def iter_contact_entries(
    client: Client,
) -> Iterator[tuple[BareContact | GroupchatContact, str]]:
    contacts = client.get_module("Contacts")
    for jid in iter_roster_jids(client):
        contact = contacts.get_contact(jid)
        assert isinstance(contact, BareContact)
        yield contact, contact.name

    yield client.get_own_contact(), _("Note to myself")

    for bookmark in client.get_module("Bookmarks").bookmarks:
        contact = contacts.get_contact(bookmark.jid, groupchat=True)
        assert isinstance(contact, GroupchatContact)
        yield contact, contact.name


@dataclass(frozen=True, eq=False)
class ContactIdentity:
    nick: str | None
    jid: JID | None = None
    avatar_source: GroupchatParticipant | Occupant | None = None
    aliases: tuple[str, ...] = ()

    def _identity(self) -> tuple[str | None, str | None]:
        return (None, self.nick) if self.jid is None else (self.jid.bare, None)

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, ContactIdentity):
            return NotImplemented
        return self._identity() == other._identity()

    def __hash__(self) -> int:
        return hash(self._identity())

    @property
    def display_name(self) -> str:
        if self.nick is None:
            return str(self.jid)
        if self.jid is not None:
            return f"{self.nick} ({self.jid})"
        return self.nick

    @property
    def search_text(self) -> str:
        return " ".join((self.display_name, *self.aliases))

    def sort_key(self) -> tuple[bool, str, str]:
        name = self.nick or str(self.jid)
        return self.nick is None, locale.strxfrm(name.casefold()), name


def get_search_identities(account: str | None, jid: JID | None) -> set[ContactIdentity]:
    room_users, jids = app.storage.archive.get_search_users(account, jid)
    nicks_by_jid: dict[JID, set[str]] = {}
    unidentified_nicks: set[str] = set()
    avatars: dict[tuple[str, JID | None], GroupchatParticipant | Occupant] = {}
    live_nicks: set[tuple[str, JID]] = set()

    def add_nick(
        nick: str | None,
        real_jid: JID | None,
        source: GroupchatParticipant | Occupant | None,
    ) -> None:
        if real_jid is not None:
            real_jid = real_jid.new_as_bare()
            jids.add(real_jid)
        if not nick:
            return

        if real_jid is None:
            unidentified_nicks.add(nick)
        else:
            nicks_by_jid.setdefault(real_jid, set()).add(nick)

        key = (nick, real_jid)
        if isinstance(source, GroupchatParticipant) and source.avatar_sha is not None:
            avatars[key] = source
        elif source is not None:
            avatars.setdefault(key, source)

    for nick, occupant in room_users:
        real_jid = None
        if occupant is not None and occupant.real_remote is not None:
            real_jid = occupant.real_remote.jid
        source = (
            occupant
            if occupant is not None and isinstance(occupant.avatar_sha, str)
            else None
        )
        add_nick(nick, real_jid, source)

    def add_participant(participant: GroupchatParticipant) -> None:
        real_jid = participant.real_jid
        add_nick(participant.name, real_jid, participant)
        if real_jid is not None:
            live_nicks.add((participant.name, real_jid.new_as_bare()))

    if account is not None and jid is not None:
        contact = app.get_client(account).get_module("Contacts").get_contact(jid)
        if isinstance(contact, GroupchatContact):
            for participant in contact.get_participants():
                add_participant(participant)
        elif isinstance(contact, GroupchatParticipant):
            add_participant(contact)
    else:
        for client in app.get_clients():
            contacts = client.get_module("Contacts")
            jids.update(iter_roster_jids(client))

            for contact in contacts.iter_groupchat_contacts():
                for participant in contact.get_participants():
                    add_participant(participant)

    users = {
        ContactIdentity(nick, avatar_source=avatars.get((nick, None)))
        for nick in unidentified_nicks
    }
    for real_jid, nicks in nicks_by_jid.items():
        ordered_nicks = sorted(
            nicks,
            key=lambda nick: (
                (nick, real_jid) not in live_nicks,
                (nick, real_jid) not in avatars,
                locale.strxfrm(nick.casefold()),
                nick,
            ),
        )
        nick, *aliases = ordered_nicks
        sources = [
            avatars[(name, real_jid)]
            for name in ordered_nicks
            if (name, real_jid) in avatars
        ]
        avatar = next(
            (source for source in sources if isinstance(source.avatar_sha, str)),
            sources[0] if sources else None,
        )
        users.add(
            ContactIdentity(
                nick, jid=real_jid, avatar_source=avatar, aliases=tuple(aliases)
            )
        )

    jid_only_users = {ContactIdentity(None, jid.new_as_bare()) for jid in jids}
    return users | (jid_only_users - users)
