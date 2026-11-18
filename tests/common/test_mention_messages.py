# SPDX-FileCopyrightText: Contributors to Gajim <https://gajim.org/>
#
# SPDX-License-Identifier: GPL-3.0-only

import unittest
from unittest.mock import Mock

from nbxmpp.modules.mentions import parse_mentions
from nbxmpp.modules.omemo import create_omemo_message
from nbxmpp.namespaces import Namespace
from nbxmpp.protocol import JID
from nbxmpp.protocol import Message
from nbxmpp.structs import Mention
from nbxmpp.structs import OMEMOMessage

from gajim.common.modules.contacts import GroupchatContact
from gajim.common.modules.message import build_message_stanza
from gajim.common.modules.omemo import ALLOWED_TAGS
from gajim.common.modules.omemo import OMEMO
from gajim.common.structs import OutgoingMessage
from gajim.common.structs import ReplyData


class MentionMessagesTest(unittest.TestCase):
    def setUp(self) -> None:
        self.contact = Mock(spec=GroupchatContact)
        self.contact.settings = Mock()
        self.contact.jid = JID.from_string("room@example.test")
        self.contact.type_string = "groupchat"
        self.own_jid = JID.from_string("alice@example.test/device")
        self.mentions = (
            Mention(occupant_id="alice", begin=0, end=5),
            Mention(occupant_id="bob", begin=6, end=9, active=True),
        )

    def message(
        self, *, correct_id: str | None = None, reply_data: ReplyData | None = None
    ) -> OutgoingMessage:
        return OutgoingMessage(
            account="test",
            contact=self.contact,
            text="Alice Bob",
            mentions=self.mentions,
            correct_id=correct_id,
            reply_data=reply_data,
        )

    def test_correction_keeps_explicit_targets(self) -> None:
        message = self.message(correct_id="previous")
        stanza = Message(node=str(build_message_stanza(message, self.own_jid)))
        data = parse_mentions(stanza)
        assert data is not None
        self.assertEqual(data.mentions, self.mentions)
        replace = stanza.getTag("replace", namespace=Namespace.CORRECT)
        assert replace is not None
        self.assertEqual(replace.getAttr("id"), "previous")

    def test_reply_ranges_are_relative_to_wire_body(self) -> None:
        fallback = "> previous\n\n"
        reply = ReplyData(
            1, self.contact.jid, "previous", None, 0, len(fallback), fallback
        )
        stanza = build_message_stanza(self.message(reply_data=reply), self.own_jid)
        data = parse_mentions(stanza)
        assert data is not None
        self.assertEqual(
            data.mentions, tuple(m.shifted(len(fallback)) for m in self.mentions)
        )
        self.assertEqual(stanza.getBody(), fallback + "Alice Bob")

    def test_omemo_wire_keeps_all_targets_but_not_plaintext(self) -> None:
        stanza = build_message_stanza(self.message(), self.own_jid)
        encrypted = OMEMOMessage(1, b"iv", {2: (b"key", False)}, b"ciphertext")
        create_omemo_message(stanza, encrypted, node_whitelist=ALLOWED_TAGS)
        wire = Message(node=str(stanza))
        data = parse_mentions(wire)
        assert data is not None
        self.assertEqual(data.mentions, self.mentions)
        self.assertNotIn("Alice Bob", str(wire))
        self.assertIsNotNone(wire.getTag("encrypted", namespace=Namespace.OMEMO_TEMP))

    def test_omemo_guard_refuses_metadata_without_consent(self) -> None:
        self.contact.settings.get.return_value = False
        with self.assertRaisesRegex(ValueError, "consent"):
            OMEMO.encrypt_message(Mock(), self.message())

    def test_outgoing_wire_uses_markup_spans_only(self) -> None:
        stanza = build_message_stanza(self.message(), self.own_jid)
        self.assertEqual(stanza.getTags("mention", namespace=Namespace.MENTIONS), [])
        markup = stanza.getTag("markup", namespace=Namespace.MARKUP)
        assert markup is not None
        first = markup.getTags("span", namespace=Namespace.MARKUP)[0]
        self.assertEqual(first.getAttr("start"), "0")
        self.assertEqual(first.getAttr("end"), "5")
        node = first.getTag("mention", namespace=Namespace.MENTIONS)
        assert node is not None
        self.assertEqual(node.getAttr("type"), Namespace.MENTIONS + "#occupant")
        self.assertEqual(node.getAttr("target"), "alice")

    def test_one_to_one_omemo_path_rejects_mentions_before_reading_consent(
        self,
    ) -> None:
        from gajim.common.modules.contacts import BareContact

        self.contact = Mock(spec=BareContact)
        self.contact.jid = JID.from_string("bob@example.test")
        self.contact.type_string = "chat"
        with self.assertRaisesRegex(ValueError, "group chat"):
            OMEMO.encrypt_message(Mock(), self.message())
