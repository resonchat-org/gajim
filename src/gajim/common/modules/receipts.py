# SPDX-FileCopyrightText: Contributors to Gajim <https://gajim.org/>
#
# SPDX-License-Identifier: GPL-3.0-only

# XEP-0184: Message Delivery Receipts

from __future__ import annotations

import datetime as dt

import nbxmpp
from nbxmpp.modules.receipts import build_receipt
from nbxmpp.namespaces import Namespace
from nbxmpp.protocol import JID
from nbxmpp.protocol import Message
from nbxmpp.structs import MessageProperties
from nbxmpp.structs import StanzaHandler

from gajim.common import app
from gajim.common import types
from gajim.common.events import ReceiptReceived
from gajim.common.modules.base import BaseModule
from gajim.common.modules.contacts import ResourceContact
from gajim.common.modules.message_util import successfully_decrypted
from gajim.common.storage.archive import models as mod
from gajim.common.structs import OutgoingMessage


class Receipts(BaseModule):
    def __init__(self, con: types.Client) -> None:
        BaseModule.__init__(self, con)

        self.handlers = [
            StanzaHandler(
                name="message",
                callback=self._process_message_receipt,
                ns=Namespace.RECEIPTS,
                priority=46,
            ),
        ]

    def _process_message_receipt(
        self, _con: types.NBXMPPClient, stanza: Message, properties: MessageProperties
    ) -> None:

        if not properties.is_receipt:
            return

        assert properties.receipt is not None
        if properties.type.is_error:
            if properties.receipt.is_request:
                return
            # Don't propagate this event further
            raise nbxmpp.NodeProcessed

        if (
            properties.type.is_groupchat
            or properties.is_self_message
            or (properties.carbon is not None and properties.carbon.is_sent)
        ):
            if properties.receipt.is_received:
                # Don't propagate this event further
                raise nbxmpp.NodeProcessed
            return

        if properties.receipt.is_request and not properties.is_mam_message:
            if not app.settings.get_account_setting(self._account, "answer_receipts"):
                return

            if properties.eme is not None:
                # Don't send receipt for message which couldn't be decrypted
                if not properties.is_encrypted:
                    return

            if not self._should_answer(properties):
                return
            self._log.info("Send receipt: %s", properties.jid)
            assert properties.remote_jid is not None
            self._send_receipt(build_receipt(stanza), properties.remote_jid)
            return

        if properties.receipt.is_received:
            self._log.info("Receipt from %s %s", properties.jid, properties.receipt.id)

            if properties.mam is not None:
                timestamp = properties.mam.timestamp
            else:
                timestamp = properties.timestamp

            timestamp = dt.datetime.fromtimestamp(timestamp, dt.UTC)

            assert properties.remote_jid is not None
            assert properties.receipt.id is not None
            receipt_data = mod.Receipt(
                account_=self._account,
                remote_jid_=properties.remote_jid,
                id=properties.receipt.id,
                timestamp=timestamp,
            )
            app.storage.archive.insert_object(receipt_data)

            app.ged.raise_event(
                ReceiptReceived(
                    account=self._account,
                    jid=properties.remote_jid,
                    receipt_id=properties.receipt.id,
                )
            )

            raise nbxmpp.NodeProcessed

    def _send_receipt(self, receipt: Message, remote_jid: JID) -> None:
        contact = self._client.get_module("Contacts").get_contact(remote_jid)
        assert not isinstance(contact, ResourceContact)
        if contact.settings.get("encryption") == "OMEMOPQ":
            message = OutgoingMessage(
                account=self._account, contact=contact, play_sound=False
            )
            message_id = receipt.getID()
            assert message_id is not None
            message.message_id = message_id
            self._client.send_message(message, stanza=receipt)
            if not message.is_encrypted:
                self._log.warning("Failed to send PQ OMEMO2 receipt to %s", remote_jid)
        else:
            self._con.connection.send(receipt)

    def _should_answer(self, properties: MessageProperties) -> bool:
        if not successfully_decrypted(properties):
            return False

        if properties.is_muc_pm:
            return True

        assert properties.jid is not None

        item = self._con.get_module("Roster").get_item(properties.jid.new_as_bare())
        if item is None:
            return False

        return item.subscription in ("from", "both")
