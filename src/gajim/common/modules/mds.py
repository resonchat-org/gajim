# SPDX-FileCopyrightText: Contributors to Gajim <https://gajim.org/>
#
# SPDX-License-Identifier: GPL-3.0-only

from __future__ import annotations

from typing import Any
from typing import cast

from dataclasses import dataclass
from dataclasses import replace
from enum import Enum

from nbxmpp.errors import BaseError
from nbxmpp.namespaces import Namespace
from nbxmpp.protocol import JID
from nbxmpp.structs import MDSData
from nbxmpp.structs import MessageProperties
from nbxmpp.task import Task

from gajim.common import app
from gajim.common import ged
from gajim.common import types
from gajim.common.events import MessageAcknowledged
from gajim.common.events import MessageReceived
from gajim.common.events import ReadStateSync
from gajim.common.events import SignedIn
from gajim.common.modules.base import BaseModule
from gajim.common.modules.contacts import BareContact
from gajim.common.modules.contacts import GroupchatContact
from gajim.common.modules.contacts import GroupchatParticipant
from gajim.common.modules.util import event_node
from gajim.common.storage.archive.models import Message
from gajim.common.util.decorators import event_filter


class _StoreResult(Enum):
    STORED = "stored"
    IGNORED = "ignored"
    QUEUED = "queued"


@dataclass(frozen=True, slots=True)
class _PendingDisplayed:
    stanza_id: str
    message_id: str | None
    send_chat_marker: bool
    by: JID | None
    archive_jid: JID


@dataclass(frozen=True, slots=True)
class _PendingRemote:
    """Remote displayed state waiting for its target message in the archive."""

    marker_id: str
    by: JID | None
    archive_jid: JID


class MDS(BaseModule):
    _nbxmpp_extends = "MDS"
    _nbxmpp_methods = ["set_mds"]

    def __init__(self, client: types.Client):
        BaseModule.__init__(self, client)
        self._register_pubsub_handler(self._mds_received)
        self._pending_publish: dict[JID, _PendingDisplayed] = {}
        self._in_flight: dict[JID, str] = {}
        self._pending_remote: dict[JID, _PendingRemote] = {}
        self._remote_mds: dict[JID, str] = {}
        self._mds_roster_fetched = False
        self.register_events(
            [
                ("signed-in", ged.CORE, self._on_signed_in),
                ("message-acknowledged", ged.CORE, self._on_message_acknowledged),
                ("message-received", ged.CORE, self._on_message_received),
            ]
        )

    def cleanup(self) -> None:
        self._pending_publish.clear()
        self._in_flight.clear()
        self._pending_remote.clear()
        self._remote_mds.clear()
        self._mds_roster_fetched = False
        BaseModule.cleanup(self)

    def request_mds(self) -> None:
        self._log.info("Request MDS")
        self._nbxmpp("MDS").get_mds(callback=self._mds_items_received)

    def publish_displayed(
        self,
        contact: types.ChatContactT,
        stanza_id: str,
        message_id: str | None = None,
        *,
        send_chat_marker: bool = True,
    ) -> None:
        """Store the displayed state, publish it once connected and caught up.

        Storing first keeps what was read while offline or during MAM catch-up.
        """
        by = contact.jid if isinstance(contact, GroupchatContact) else None
        result = self._store_read_state(
            MDSData(
                jid=contact.jid,
                stanza_id=stanza_id,
                stanza_id_by=by or self._client.jid,
            ),
            allow_unresolved=True,
        )
        if result != _StoreResult.STORED:
            return

        pending = _PendingDisplayed(
            stanza_id=stanza_id,
            message_id=message_id,
            send_chat_marker=send_chat_marker,
            by=by,
            archive_jid=self._client.get_module("MAM").get_archive_jid(contact),
        )
        if not self._publish_remote(contact.jid, contact, pending):
            self._pending_publish[contact.jid] = pending
            self._log.info(
                "Defer MDS publish for %s until connected and catch-up finished",
                contact.jid,
            )

    def queue_remote_displayed(
        self, jid: JID, marker_id: str, *, by: JID | None = None
    ) -> None:
        """Apply the marker, or queue it until its message is in the archive.

        XEP-0333 marker ids may be a message-id, MDS needs the stanza-id.
        """
        if self._try_apply_remote_marker(jid, marker_id, by):
            return

        self._queue_remote(jid, marker_id, by)

    def _queue_remote(self, jid: JID, marker_id: str, by: JID | None) -> None:
        pending = _PendingRemote(
            marker_id=marker_id,
            by=by,
            archive_jid=self._archive_jid_for_remote(by),
        )
        if self._pending_remote.get(jid) == pending:
            return

        self._log.info(
            "Queue remote displayed for %s until message %s is in archive",
            jid,
            marker_id,
        )
        self._pending_remote[jid] = pending
        self._emit_read_state(jid, marker_id)

    def _emit_read_state(self, jid: JID, marker_id: str) -> None:
        app.ged.raise_event(
            ReadStateSync(account=self._account, jid=jid, marker_id=marker_id)
        )

    def sync_read_states(self, archive_jid: JID | None = None) -> None:
        """If archive_jid is set, only chats in that archive are synced."""
        self._flush_pending_remote(archive_jid)
        read_states = app.storage.archive.get_last_read_ids(self._account)
        self._queue_local_ahead_publishes(read_states, archive_jid)
        self._publish_pending(archive_jid)
        self._reconcile_unread(read_states, archive_jid)

    def _publish_pending(self, archive_jid: JID | None) -> None:
        for jid, pending in list(self._pending_publish.items()):
            if self._in_scope(pending.archive_jid, archive_jid):
                self._publish_remote(jid, self._chat_contact(jid), pending)

    def _reconcile_unread(
        self, read_states: list[tuple[JID, str]], archive_jid: JID | None = None
    ) -> None:
        """Recompute unread counts from the stored read states.

        Read states and MAM messages arrive in any order during catch-up, so
        counts are only reliable once it finished.
        """
        mam = self._client.get_module("MAM")
        own_archive = self._client.jid

        for jid, stanza_id in read_states:
            contact = self._chat_contact(jid)
            if contact is not None:
                contact_archive = mam.get_archive_jid(contact)
            elif archive_jid is not None and jid == archive_jid:
                contact_archive = jid
            else:
                contact_archive = own_archive

            if not self._in_scope(contact_archive, archive_jid):
                continue
            if not mam.is_archive_catch_up_finished(contact_archive):
                continue

            self._emit_read_state(jid, stanza_id)

    def _flush_pending_remote(self, archive_jid: JID | None = None) -> None:
        for pending_jid, pending in list(self._pending_remote.items()):
            if self._in_scope(pending.archive_jid, archive_jid):
                self._retry_remote_marker(pending_jid, pending)

    def _retry_remote_marker(self, jid: JID, pending: _PendingRemote) -> None:
        if (
            self._try_apply_remote_marker(jid, pending.marker_id, pending.by)
            and self._pending_remote.get(jid) is pending
        ):
            self._pending_remote.pop(jid, None)

    def _try_apply_remote_marker(
        self, jid: JID, marker_id: str, by: JID | None
    ) -> bool:
        """Return False if the marker has to stay queued."""
        message = app.storage.archive.get_message_for_marker(
            self._account, jid, marker_id
        )
        if message is None or message.stanza_id is None:
            return False

        stanza_id_by = by or self._client.jid
        result = self._store_read_state(
            MDSData(jid=jid, stanza_id=message.stanza_id, stanza_id_by=stanza_id_by),
            resolved_message=message,
        )
        return result != _StoreResult.QUEUED

    @event_filter(["account"])
    def _on_signed_in(self, _event: SignedIn) -> None:
        self.sync_read_states()

    @event_filter(["account"])
    def _on_message_received(self, event: MessageReceived) -> None:
        pending = self._pending_remote.get(event.jid)
        if pending is not None:
            self._retry_remote_marker(event.jid, pending)

    @event_filter(["account"])
    def _on_message_acknowledged(self, event: MessageAcknowledged) -> None:
        if event.stanza_id is None:
            return

        contact = self._chat_contact(event.jid)
        if contact is None:
            return

        self.publish_displayed(
            contact,
            event.stanza_id,
            send_chat_marker=False,
        )

    def _publish_remote(
        self,
        jid: JID,
        contact: types.ChatContactT | None,
        pending: _PendingDisplayed,
    ) -> bool:
        """Return True if publishing started.

        The pending state is kept until set_mds succeeds or PEP confirms it.
        """
        if not self._can_publish(pending.archive_jid):
            return False

        self._pending_publish[jid] = pending

        if (
            pending.send_chat_marker
            and pending.message_id is not None
            and contact is not None
        ):
            mds_assist_sent = self._client.get_module(
                "ChatMarkers"
            ).send_displayed_marker(contact, pending.message_id, pending.stanza_id)
            if mds_assist_sent:
                pending = replace(pending, send_chat_marker=False)
                self._pending_publish[jid] = pending

        if jid in self._in_flight:
            return True

        self._in_flight[jid] = pending.stanza_id
        self._nbxmpp("MDS").set_mds(
            jid,
            pending.stanza_id,
            pending.by,
            callback=self._on_mds_published,
            user_data=(jid, pending.stanza_id),
        )
        return True

    def _on_mds_published(self, task: Task) -> None:
        jid, stanza_id = cast(tuple[JID, str], task.get_user_data())
        if self._in_flight.get(jid) == stanza_id:
            self._in_flight.pop(jid, None)
        try:
            task.finish()
        except BaseError as error:
            self._log.warning("MDS publish failed for %s: %s", jid, error)
            return

        self._confirm_remote_state(jid, stanza_id)
        self._log.info("MDS published for %s", jid)

        pending = self._pending_publish.get(jid)
        if pending is not None:
            self._publish_remote(jid, self._chat_contact(jid), pending)

    def _confirm_remote_state(self, jid: JID, stanza_id: str) -> None:
        self._remote_mds[jid] = stanza_id
        pending = self._pending_publish.get(jid)
        if pending is not None and pending.stanza_id == stanza_id:
            self._pending_publish.pop(jid, None)

    def _chat_contact(self, jid: JID) -> types.ChatContactT | None:
        contact = self._get_contact_if_exists(jid)
        if isinstance(contact, BareContact | GroupchatContact | GroupchatParticipant):
            return contact
        return None

    def _mds_items_received(self, task: Task) -> None:
        try:
            data = cast(list[MDSData] | None, task.finish())
        except BaseError as error:
            self._log.info("Unable to request MDS: %s", error)
            return

        self._remote_mds.clear()
        self._mds_roster_fetched = True

        if not data:
            self._log.info("No MDS items found")
            self.sync_read_states()
            return

        for mds_data in data:
            if mds_data.jid and mds_data.stanza_id:
                self._confirm_remote_state(mds_data.jid, mds_data.stanza_id)
            self._store_read_state(mds_data)

        self.sync_read_states()

    @event_node(Namespace.MDS)
    def _mds_received(
        self, _client: types.Client, _stanza: Any, properties: MessageProperties
    ) -> None:
        if not properties.pubsub_event:
            return

        data = properties.pubsub_event.data
        if data is None:
            return

        assert isinstance(data, MDSData)
        if data.jid and data.stanza_id:
            self._confirm_remote_state(data.jid, data.stanza_id)
        self._store_read_state(data)

    def _queue_local_ahead_publishes(
        self,
        read_states: list[tuple[JID, str]],
        archive_jid: JID | None = None,
    ) -> None:
        mam = self._client.get_module("MAM")

        for jid, stanza_id in read_states:
            contact = self._chat_contact(jid)
            if contact is None:
                continue

            contact_archive = mam.get_archive_jid(contact)
            if not self._in_scope(contact_archive, archive_jid):
                continue
            if not self._can_publish(contact_archive):
                continue

            remote_id = self._remote_mds.get(jid)
            if remote_id == stanza_id or jid in self._pending_publish:
                continue

            local_msg = app.storage.archive.get_message_for_marker(
                self._account, jid, stanza_id
            )
            if local_msg is None:
                continue

            if remote_id is not None:
                remote_msg = app.storage.archive.get_message_for_marker(
                    self._account, jid, remote_id
                )
                if remote_msg is None or not self._is_newer(local_msg, remote_msg):
                    continue

            by = jid if isinstance(contact, GroupchatContact) else None
            self._log.info(
                "Queue MDS publish for local-ahead state %s (%s)", jid, stanza_id
            )
            self._pending_publish[jid] = _PendingDisplayed(
                stanza_id=stanza_id,
                message_id=local_msg.id,
                send_chat_marker=False,
                by=by,
                archive_jid=contact_archive,
            )

    def _store_read_state(
        self,
        data: MDSData,
        *,
        allow_unresolved: bool = False,
        resolved_message: Message | None = None,
    ) -> _StoreResult:
        if not data.jid or not data.stanza_id:
            self._log.warning("Received invalid MDS data: %s", data)
            return _StoreResult.IGNORED

        current_id = app.storage.archive.get_contact_value(
            self._account, data.jid, "last_read_id"
        )
        if current_id == data.stanza_id:
            self._emit_read_state(data.jid, data.stanza_id)
            return _StoreResult.IGNORED

        message = resolved_message
        if message is None and (current_id is not None or not allow_unresolved):
            message = app.storage.archive.get_message_for_marker(
                self._account, data.jid, data.stanza_id
            )
        if message is None and not allow_unresolved:
            self._queue_remote(data.jid, data.stanza_id, data.stanza_id_by)
            return _StoreResult.QUEUED

        if current_id is not None and message is not None:
            current_message = app.storage.archive.get_message_for_marker(
                self._account, data.jid, current_id
            )
            if current_message is None:
                if not allow_unresolved:
                    self._queue_remote(data.jid, data.stanza_id, data.stanza_id_by)
                    return _StoreResult.QUEUED
            elif not self._is_newer(message, current_message):
                self._log.info(
                    "Ignore older MDS state: %s (current: %s)",
                    data.stanza_id,
                    current_id,
                )
                return _StoreResult.IGNORED

        self._log.info("Read state (MDS): %s - %s", data.jid, data.stanza_id)
        app.storage.archive.set_read_state(self._account, data.jid, data.stanza_id)

        self._emit_read_state(data.jid, data.stanza_id)
        return _StoreResult.STORED

    def _can_publish(self, archive_jid: JID) -> bool:
        return (
            self._mds_roster_fetched
            and app.account_is_connected(self._account)
            and self._client.get_module("MAM").is_archive_catch_up_finished(archive_jid)
        )

    @staticmethod
    def _in_scope(archive_jid: JID, scope: JID | None) -> bool:
        return scope is None or archive_jid == scope

    def _archive_jid_for_remote(self, by: JID | None) -> JID:
        if by is not None:
            return by
        return self._client.jid

    @staticmethod
    def _is_newer(message: Message, current: Message) -> bool:
        assert message.pk is not None and current.pk is not None
        return (message.timestamp, message.pk) > (current.timestamp, current.pk)
