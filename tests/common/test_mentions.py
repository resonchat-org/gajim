# SPDX-FileCopyrightText: Contributors to Gajim <https://gajim.org/>
#
# SPDX-License-Identifier: GPL-3.0-only

from typing import Any

import dataclasses
import json
import unittest

from nbxmpp.namespaces import Namespace
from nbxmpp.protocol import JID
from nbxmpp.structs import Mention
from nbxmpp.structs import MentionsData

from gajim.common.mentions import deserialize_mentions
from gajim.common.mentions import MentionContext
from gajim.common.mentions import MentionDecision
from gajim.common.mentions import remove_ranges
from gajim.common.mentions import resolve_mentions
from gajim.common.mentions import serialize_mentions
from gajim.common.mentions import slice_mentions


class MentionsTest(unittest.TestCase):
    def setUp(self):
        self.context = MentionContext(
            own_jid=JID.from_string("alice@example.test/device"),
            room_jid=JID.from_string("room@example.test"),
            occupant_jid=JID.from_string("room@example.test/Alice"),
            occupant_id="stable-alice",
            role="moderator",
            affiliation="owner",
            hats=frozenset({"urn:example:reader"}),
        )

    def decide(
        self,
        mention: Mention,
        *,
        groups: bool = True,
    ) -> MentionDecision:
        return resolve_mentions(
            MentionsData((mention,), 1),
            self.context,
            groups=groups,
        )

    def test_identity_not_spelling(self):
        mention = Mention(occupant_id="stable-alice")
        self.assertTrue(self.decide(mention).notify)
        self.context = dataclasses.replace(
            self.context, occupant_jid=JID.from_string("room@example.test/NewNick")
        )
        self.assertTrue(self.decide(mention).notify)
        self.assertFalse(self.decide(Mention(occupant_id="another-alice")).addressed)

    def test_old_jid_and_noping_api_are_not_supported(self):
        cases: tuple[dict[str, Any], ...] = (
            {"jid": self.context.own_jid},
            {"occupant_id": "alice", "noping": True},
        )
        for values in cases:
            with self.subTest(values=values), self.assertRaises(TypeError):
                Mention(**values)

    def test_active(self):
        self.context = dataclasses.replace(self.context, active=False)
        self.assertFalse(
            self.decide(Mention(occupant_id="stable-alice", active=True)).notify
        )
        self.assertTrue(self.decide(Mention(occupant_id="stable-alice")).notify)

    def test_groups(self):
        for group, uri, expected in (
            ("channel", None, True),
            ("moderators", None, True),
            ("participants", None, False),
            ("visitors", None, False),
            ("owners", None, True),
            ("admins", None, False),
            ("members", None, False),
            ("none", None, False),
            ("hats", "urn:example:reader", True),
            ("hats", "urn:other", False),
            ("space", "xmpp:space@example.test", False),
        ):
            with self.subTest(group=group, uri=uri):
                mention = Mention(group=Namespace.MENTIONS + "#" + group, uri=uri)
                self.assertEqual(self.decide(mention).notify, expected)

    def test_group_preference_does_not_disable_individuals(self):
        self.assertFalse(
            self.decide(
                Mention(group=Namespace.MENTIONS + "#channel"), groups=False
            ).notify
        )
        self.assertTrue(
            self.decide(Mention(occupant_id="stable-alice"), groups=False).notify
        )

    def test_unknown_group_does_not_notify(self):
        self.assertFalse(self.decide(Mention(group="urn:example:unknown")).notify)

    def test_json_round_trip(self):
        mentions = (
            Mention(
                occupant_id="stable-alice",
                begin=0,
                end=5,
                active=True,
            ),
        )
        self.assertEqual(
            deserialize_mentions(json.loads(json.dumps(serialize_mentions(mentions)))),
            mentions,
        )

    def test_quote_coordinate_mapping(self):
        mention = Mention(occupant_id="stable-alice", begin=9, end=14)
        local = slice_mentions((mention,), 5, 15)
        mapped = remove_ranges(local, [(0, 2)])
        self.assertEqual((mapped[0].begin, mapped[0].end), (2, 7))
        self.assertIsNone(remove_ranges(local, [(3, 6)])[0].begin)
