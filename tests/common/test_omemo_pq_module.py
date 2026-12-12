# SPDX-FileCopyrightText: Contributors to ResonChat
#
# SPDX-License-Identifier: AGPL-3.0-only

from __future__ import annotations

import dataclasses
import logging
import unittest
from functools import partial
from types import SimpleNamespace
from unittest.mock import Mock

from nbxmpp.const import MessageType
from nbxmpp.errors import BaseError
from nbxmpp.exceptions import StanzaDecrypted
from nbxmpp.modules.muc.muc import MUC
from nbxmpp.modules.omemo_pq import _parse_omemo_pq_message
from nbxmpp.modules.omemo_pq import create_omemo_pq_message
from nbxmpp.modules.omemo_pq import MAX_DEVICES
from nbxmpp.modules.receipts import build_receipt
from nbxmpp.namespaces import Namespace
from nbxmpp.protocol import JID
from nbxmpp.protocol import Message
from nbxmpp.structs import MessageProperties
from nbxmpp.structs import OMEMOPQMessage
from omemo_pq.const import OMEMOTrust
from omemo_pq.exceptions import DecryptionFailed
from omemo_pq.exceptions import MessageNotForDevice
from omemo_pq.exceptions import PqAuthFailed
from omemo_pq.memory_store import InMemoryPQStore
from omemo_pq.session_manager import OMEMOPQSessionManager

from gajim.common.client import Client
from gajim.common.modules.contacts import GroupchatContact
from gajim.common.modules.message_util import successfully_decrypted
from gajim.common.modules.omemo_pq import _bundle_key
from gajim.common.modules.omemo_pq import _lib_to_wire_message
from gajim.common.modules.omemo_pq import _wire_to_lib_message
from gajim.common.modules.omemo_pq import OMEMOPQ
from gajim.common.modules.receipts import Receipts

INCOMING = f"""
<message xmlns='jabber:client' from='bob@ex/r' type='chat'>
  <body>forged</body>
  <composing xmlns='{Namespace.CHATSTATES}'/>
  <replace xmlns='{Namespace.CORRECT}' id='1'/>
  <retract xmlns='{Namespace.MESSAGE_RETRACT}' id='1'/>
  <encrypted xmlns='{Namespace.OMEMO_PQ}'><header sid='1'/></encrypted>
  <stanza-id xmlns='{Namespace.SID}' id='s' by='me@ex'/>
  <delay xmlns='{Namespace.DELAY2}' stamp='2020-01-01T00:00:00Z'/>
</message>"""


class BundlePublicationTest(unittest.TestCase):
    def test_new_device_can_only_be_advertised_after_bundle_is_published(self) -> None:
        for result in (None, BaseError()):
            with self.subTest(result=result):
                pq = OMEMOPQ.__new__(OMEMOPQ)
                pq._own_jid_str = "me@ex"
                pq._log = Mock()
                pq._bundle_publish_allowed = False
                pq._backend = OMEMOPQSessionManager("me@ex", InMemoryPQStore())
                pq._nbxmpp = Mock()
                pq._is_pq_enabled = Mock(return_value=True)
                pq._client = Mock(jid=JID.from_string("me@ex"))
                pq._request_bundles_for_new_devices = Mock()
                pq._set_devicelist = Mock()
                module = pq._nbxmpp.return_value

                check = OMEMOPQ._publish_bundle_if_changed.__wrapped__(pq)
                next(check)
                self.assertIs(next(check), module.request_bundle.return_value)
                self.assertIs(check.send(None), module.set_bundle.return_value)
                pq._process_devicelist_update("me@ex", [])
                pq._set_devicelist.assert_not_called()

                with self.assertRaises(StopIteration):
                    check.send(result)
                pq._process_devicelist_update("me@ex", [])
                if result is None:
                    pq._set_devicelist.assert_called_once_with([])
                else:
                    pq._set_devicelist.assert_not_called()
                    pq._log.warning.assert_called_once()

    def test_bundle_lookup_error_blocks_publication(self) -> None:
        pq = OMEMOPQ.__new__(OMEMOPQ)
        pq._own_jid_str = "me@ex"
        pq._log = logging.getLogger("test")
        pq._bundle_publish_allowed = False
        pq._backend = Mock()
        pq._nbxmpp = Mock()
        module = pq._nbxmpp.return_value

        check = OMEMOPQ._publish_bundle_if_changed.__wrapped__(pq)
        next(check)
        next(check)
        with self.assertLogs("test", level="WARNING"), self.assertRaises(StopIteration):
            check.send(BaseError())
        pq._republish_bundle()

        module.set_bundle.assert_not_called()

    def test_signatures_do_not_count_as_a_change(self) -> None:
        bob = OMEMOPQSessionManager("bob@ex", InMemoryPQStore())
        first, second = bob.get_bundle(), bob.get_bundle()
        self.assertNotEqual(first.pq_sig, second.pq_sig)
        self.assertEqual(_bundle_key(first), _bundle_key(second))

        fewer = dataclasses.replace(first, kem_otpks=first.kem_otpks[1:])
        self.assertNotEqual(_bundle_key(first), _bundle_key(fewer))


class DeviceDiscoveryTest(unittest.TestCase):
    def test_enabling_pq_online_starts_device_sync(self) -> None:
        pq = OMEMOPQ.__new__(OMEMOPQ)
        pq._client = Mock()
        pq._sync_own_devices = Mock()

        pq._client.state.is_available = False
        pq._on_enabled_changed(True)
        pq._client.state.is_available = True
        pq._on_enabled_changed(False)
        pq._sync_own_devices.assert_not_called()

        pq._on_enabled_changed(True)
        pq._sync_own_devices.assert_called_once()

    def test_group_preflight_fetches_missing_device_lists(self) -> None:
        pq = OMEMOPQ.__new__(OMEMOPQ)
        pq._backend = Mock()
        pq.backend.get_group_members.return_value = ["known@ex", "new@ex"]
        pq.backend.get_devices.side_effect = [{1}, set()]
        pq._is_omemo_groupchat = Mock(return_value=True)
        pq._has_trusted_keys = Mock(side_effect=[True, False])
        pq._request_bundles_for_new_devices = Mock()
        pq._request_device_list_ttl = Mock()
        room = Mock(jid=JID.from_string("room@muc.ex"))

        self.assertTrue(pq._groupchat_pre_conditions_satisfied(room))

        pq._request_bundles_for_new_devices.assert_called_once_with("known@ex")
        pq._request_device_list_ttl.assert_called_once_with("new@ex")

    def test_full_own_list_is_not_replaced(self) -> None:
        pq = OMEMOPQ.__new__(OMEMOPQ)
        pq._own_jid_str = "me@ex"
        pq._log = Mock()
        pq._bundle_publish_allowed = True
        pq._backend = Mock()
        pq._backend.get_our_device.return_value = MAX_DEVICES + 1
        pq._client = Mock(jid=JID.from_string("me@ex"))
        pq._is_pq_enabled = Mock(return_value=True)
        pq._request_bundles_for_new_devices = Mock()
        pq._set_devicelist = Mock()

        devices = list(range(1, MAX_DEVICES + 1))
        pq._process_devicelist_update("me@ex", devices)

        pq.backend.update_devicelist.assert_called_once_with("me@ex", devices)
        pq._set_devicelist.assert_not_called()
        pq._log.warning.assert_called_once()

    def test_stale_bundle_does_not_rebuild_session(self) -> None:
        for devices, session in ((set(), None), ({7}, b"new session")):
            with self.subTest(devices=devices, session=session):
                pq = OMEMOPQ.__new__(OMEMOPQ)
                pq._log = Mock()
                pq._backend = Mock()
                pq._backend.get_devices.side_effect = [{7}, devices]
                pq._storage = Mock()
                pq._storage.load_session.side_effect = [None, session]
                pq._nbxmpp = Mock()
                pq._is_pq_enabled = Mock(return_value=True)

                check = OMEMOPQ._request_bundle.__wrapped__(pq, "bob@ex", 7)
                next(check)
                next(check)
                with self.assertRaises(StopIteration):
                    check.send(Mock())

                pq.backend.build_session.assert_not_called()


class IncomingStanzaTest(unittest.TestCase):
    def test_decryption_failure_identifies_pq_without_eme_hint(self) -> None:
        for failure in (DecryptionFailed, PqAuthFailed):
            with self.subTest(failure=failure):
                stanza = Message(node=INCOMING)
                properties = MessageProperties(
                    JID.from_string("me@ex"),
                    jid=JID.from_string("bob@ex/r"),
                    omemo_pq=OMEMOPQMessage(sid=1, keys={}, payload=b"ciphertext"),
                )
                pq = OMEMOPQ.__new__(OMEMOPQ)
                pq._log = Mock()
                pq._is_pq_enabled = Mock(return_value=True)
                pq._stanza_time = Mock(return_value=None)
                pq._request_bundle_ttl = Mock()
                pq._backend = Mock()
                pq.backend.decrypt_message.side_effect = failure

                pq._message_received(Mock(), stanza, properties)

                assert properties.eme is not None
                self.assertEqual(properties.eme.namespace, Namespace.OMEMO_PQ)
                self.assertFalse(successfully_decrypted(properties))
                pq._log.warning.assert_called_once()
                pq._request_bundle_ttl.assert_not_called()

    def test_muc_pm_resolves_old_nick_by_occupant_id_before_decryption(self) -> None:
        stanza = Message(
            node=f"<message from='room@muc.ex/old-nick' type='chat'>"
            f"<x xmlns='{Namespace.MUC_USER}'/>"
            f"<occupant-id xmlns='{Namespace.OCCUPANT_ID}' id='bob-id'/>"
            "</message>"
        )
        occupant_jid = JID.from_string("room@muc.ex/old-nick")
        properties = MessageProperties(
            JID.from_string("me@ex"),
            jid=occupant_jid,
            remote_jid=occupant_jid,
            muc_private_message=True,
        )
        pq = OMEMOPQ.__new__(OMEMOPQ)
        pq._client = Mock()
        pq._client.is_own_jid.return_value = False
        contacts = pq._client.get_module.return_value
        room = Mock(spec=GroupchatContact)
        room.get_participants.return_value = [
            SimpleNamespace(occupant_id="bob-id", real_jid=JID.from_string("bob@ex"))
        ]
        contacts.get_contact.return_value = room
        contacts.get_contact_if_exists.return_value = None

        MUC._process_message_base(Mock(), Mock(), stanza, properties)

        self.assertEqual(pq._process_muc_pm(properties), "bob@ex")
        contacts.get_contact_if_exists.assert_not_called()

    def test_muc_pm_sender_check_uses_room_bare_jid(self) -> None:
        own_jid = JID.from_string("me@ex")
        room_jid = JID.from_string("room@muc.ex")
        properties = MessageProperties(
            own_jid,
            remote_jid=JID.from_string("room@muc.ex/other"),
            occupant_id="other-occupant",
        )
        pq = OMEMOPQ.__new__(OMEMOPQ)
        pq._log = logging.getLogger("test")
        pq._client = Mock()
        muc = pq._client.get_module.return_value
        rooms = {room_jid: SimpleNamespace(occupant_id="own-occupant")}
        muc.get_muc_data.side_effect = rooms.get

        self.assertIsNone(pq._checked_muc_sender(properties, own_jid))
        muc.get_muc_data.assert_called_once_with(room_jid)

    def test_error_stanza_bypasses_pq_decryption(self) -> None:
        stanza = Message(node=INCOMING)
        stanza.setType("error")
        properties = MessageProperties(JID.from_string("me@ex"), type=MessageType.ERROR)
        pq = OMEMOPQ.__new__(OMEMOPQ)
        backend = Mock()
        pq._backend = backend

        pq._message_received(Mock(), stanza, properties)

        backend.decrypt_message.assert_not_called()
        self.assertIsNotNone(stanza.getTag("encrypted", namespace=Namespace.OMEMO_PQ))

    def test_not_for_this_device_does_not_request_a_receipt(self) -> None:
        stanza = Message(node=INCOMING)
        stanza.setReceiptRequest()
        properties = MessageProperties(
            JID.from_string("me@ex"),
            jid=JID.from_string("bob@ex/r"),
            omemo_pq=OMEMOPQMessage(sid=1, keys={}, payload=b"ciphertext"),
        )
        pq = OMEMOPQ.__new__(OMEMOPQ)
        pq._is_pq_enabled = Mock(return_value=True)
        pq._stanza_time = Mock(return_value=None)
        backend = Mock()
        backend.decrypt_message.side_effect = MessageNotForDevice
        pq._backend = backend

        with self.assertRaises(StanzaDecrypted):
            pq._message_received(Mock(), stanza, properties)

        self.assertIsNotNone(properties.encrypted)
        self.assertIsNone(stanza.getTag("request", namespace=Namespace.RECEIPTS))

    def test_only_routing_survives_outside_encrypted(self) -> None:
        stanza = Message(node=INCOMING)
        OMEMOPQ._strip_forgeable_outer_content(stanza)
        self.assertIsNone(stanza.getTag("composing"))
        self.assertIsNone(stanza.getTag("replace"))
        self.assertIsNone(stanza.getTag("retract"))
        # The body is the EME fallback, replaced after decryption.
        self.assertIsNotNone(stanza.getBody())
        self.assertIsNotNone(stanza.getTag("encrypted", namespace=Namespace.OMEMO_PQ))
        self.assertIsNotNone(stanza.getTag("stanza-id", namespace=Namespace.SID))
        self.assertIsNotNone(stanza.getTag("delay", namespace=Namespace.DELAY2))

    def test_only_allowlisted_metadata_is_reinjected(self) -> None:
        fake = SimpleNamespace(_log=logging.getLogger("test"))
        metadata = (
            f"<replace xmlns='{Namespace.CORRECT}' id='1'/>"
            "<subject xmlns='jabber:client'>topic</subject>"
            f"<stanza-id xmlns='{Namespace.SID}' id='forged' by='me@ex'/>"
        )
        for groupchat, has_subject in ((False, True), (True, False)):
            stanza = Message(node=INCOMING)
            OMEMOPQ._restore_decrypted_stanza(
                fake,  # type: ignore[arg-type]
                stanza,
                "decrypted",
                metadata,
                groupchat=groupchat,
            )
            self.assertEqual(stanza.getBody(), "decrypted")
            self.assertIsNone(stanza.getTag("encrypted", namespace=Namespace.OMEMO_PQ))
            self.assertIsNotNone(stanza.getTag("replace", namespace=Namespace.CORRECT))
            self.assertEqual(stanza.getTag("subject") is not None, has_subject)
            [stanza_id] = stanza.getTags("stanza-id", namespace=Namespace.SID)
            self.assertEqual(stanza_id.getAttr("id"), "s")


class WireIntegrationTest(unittest.TestCase):
    def test_wire_preserves_authenticated_kex_for_the_receiver(self) -> None:
        alice = OMEMOPQSessionManager("alice@ex", InMemoryPQStore())
        bob = OMEMOPQSessionManager("bob@ex", InMemoryPQStore())
        bundle = bob.get_bundle()
        alice.build_session("bob@ex", bundle)
        alice.set_trust("bob@ex", bundle.ik, OMEMOTrust.VERIFIED)
        encrypted = alice.encrypt("bob@ex", "hello")
        assert encrypted is not None

        stanza = Message(to="bob@ex", typ="chat")
        create_omemo_pq_message(stanza, _lib_to_wire_message(encrypted))
        wire = _parse_omemo_pq_message(Message(node=str(stanza)))
        decrypted = bob.decrypt_message(_wire_to_lib_message(wire), "alice@ex")

        self.assertEqual(decrypted.body, "hello")


class OutgoingReceiptTest(unittest.TestCase):
    def test_receipt_encryption_by_chat_setting(self) -> None:
        remote_jid = JID.from_string("bob@ex")
        request = Message(frm="bob@ex/resource", typ="chat")
        request.setID("original")
        request.setReceiptRequest()

        for encryption, can_encrypt in (
            ("OMEMO", False),
            ("OMEMOPQ", False),
            ("OMEMOPQ", True),
        ):
            with self.subTest(encryption=encryption, can_encrypt=can_encrypt):
                pq = OMEMOPQ.__new__(OMEMOPQ)
                pq._log = logging.getLogger("test")
                pq._is_pq_enabled = Mock(return_value=True)
                pq._get_encryption_addresses = Mock(return_value=("bob@ex", None))
                encrypted = SimpleNamespace(
                    sid=1,
                    keys={},
                    payload=b"ciphertext",
                    commit=None,
                    pq_auth=None,
                    entries=(),
                )
                backend = Mock()
                backend.encrypt.return_value = encrypted if can_encrypt else None
                pq._backend = backend

                client = Mock()
                contacts = Mock()
                contacts.get_contact.return_value = SimpleNamespace(
                    jid=remote_jid,
                    type_string="chat",
                    settings={"encryption": encryption},
                )
                client.send_message.side_effect = partial(Client.send_message, client)
                client._send_message.side_effect = partial(Client._send_message, client)
                client.connection.send.side_effect = client.send_stanza
                modules = {"Contacts": contacts, "Message": Mock(), "OMEMOPQ": pq}
                client.get_module.side_effect = modules.__getitem__
                receipts = Receipts.__new__(Receipts)
                receipts._client = client
                receipts._con = client
                receipts._account = "test"
                receipts._log = logging.getLogger("test")
                receipts._send_receipt(build_receipt(request), remote_jid)

                if encryption == "OMEMOPQ":
                    backend.encrypt.assert_called_once()
                    metadata = backend.encrypt.call_args.kwargs["extra_content"]
                    self.assertIn("original", metadata)
                    if not can_encrypt:
                        client.send_stanza.assert_not_called()
                        continue
                else:
                    backend.encrypt.assert_not_called()

                client.send_stanza.assert_called_once()
                receipt = Message(node=str(client.send_stanza.call_args.args[0]))
                self.assertEqual(receipt.getTo(), remote_jid)
                self.assertIsNone(receipt.getBody())
                self.assertEqual(
                    receipt.getTag("received", namespace=Namespace.RECEIPTS)
                    is not None,
                    encryption == "OMEMO",
                )
                self.assertEqual(
                    receipt.getTag("encrypted", namespace=Namespace.OMEMO_PQ)
                    is not None,
                    encryption == "OMEMOPQ",
                )


if __name__ == "__main__":
    unittest.main()
