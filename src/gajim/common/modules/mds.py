# SPDX-FileCopyrightText: Contributors to Gajim <https://gajim.org/>
#
# SPDX-License-Identifier: GPL-3.0-only

from __future__ import annotations

from typing import Any
from typing import cast

from dataclasses import dataclass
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
from gajim.common.events import MessageReceived
from gajim.common.events import ReadStateSync
from gajim.common.events import SignedIn
from gajim.common.modules.base import BaseModule
from gajim.common.modules.util import event_node
from gajim.common.storage.archive.models import Message
from gajim.common.util.decorators import event_filter


class _StoreResult(Enum):
    STORED = "stored"
    IGNORED = "ignored"
    QUEUED = "queued"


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
        self._pending_remote: dict[JID, _PendingRemote] = {}
        self.register_events(
            [
                ("signed-in", ged.CORE, self._on_signed_in),
                ("message-received", ged.CORE, self._on_message_received),
            ]
        )

    def cleanup(self) -> None:
        self._pending_remote.clear()
        BaseModule.cleanup(self)

    def request_mds(self) -> None:
        self._log.info("Request MDS")
        self._nbxmpp("MDS").get_mds(callback=self._mds_items_received)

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

    def _mds_items_received(self, task: Task) -> None:
        try:
            data = cast(list[MDSData] | None, task.finish())
        except BaseError as error:
            self._log.info("Unable to request MDS: %s", error)
            return

        if not data:
            self._log.info("No MDS items found")
            self.sync_read_states()
            return

        for mds_data in data:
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
        self._store_read_state(data)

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
