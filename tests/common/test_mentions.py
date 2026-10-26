# SPDX-FileCopyrightText: Contributors to Gajim <https://gajim.org/>
#
# SPDX-License-Identifier: GPL-3.0-only

import dataclasses
import json
import unittest

from nbxmpp.modules.mentions import MentionPermissions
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
        permissions: MentionPermissions | None = None,
        sender_role: str | None = None,
    ) -> MentionDecision:
        return resolve_mentions(
            MentionsData((mention,), 1),
            self.context,
            groups=groups,
            permissions=permissions,
            sender_role=sender_role,
        )

    def test_identity_not_spelling(self):
        mention = Mention(occupant_id="stable-alice")
        self.assertTrue(self.decide(mention).notify)
        self.context = dataclasses.replace(
            self.context, occupant_jid=JID.from_string("room@example.test/NewNick")
        )
        self.assertTrue(self.decide(mention).notify)
        self.assertFalse(self.decide(Mention(occupant_id="another-alice")).addressed)

    def test_private_jid_is_not_a_room_identity(self):
        self.assertFalse(
            self.decide(Mention(jid=JID.from_string("alice@example.test"))).addressed
        )
        self.assertTrue(self.decide(Mention(jid=self.context.occupant_jid)).addressed)

    def test_no_ping_is_distinct_from_addressing(self):
        decision = self.decide(Mention(occupant_id="stable-alice", noping=True))
        self.assertTrue(decision.addressed)
        self.assertFalse(decision.notify)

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
            ("owner", None, True),
            ("admin", None, False),
            ("member", None, False),
            ("none", None, False),
            ("hats", "urn:example:reader", True),
            ("hats", "urn:other", False),
            ("space", "xmpp:space@example.test", False),
            ("server", "xmpp:example.test", True),
            ("server", "xmpp:other.test", False),
            ("channel", "xmpp:other-room@example.test", False),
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

    def test_permissions_and_original_count(self):
        data = MentionsData((Mention(occupant_id="stable-alice"),), 9)
        permissions = MentionPermissions(2, (("individual", "participants"),))
        self.assertFalse(
            resolve_mentions(
                data, self.context, permissions=permissions, sender_role="moderator"
            ).notify
        )
        self.assertFalse(
            resolve_mentions(
                MentionsData(data.mentions, 1), self.context, permissions=permissions
            ).notify
        )

    def test_unknown_modifier_never_guesses_notification_intent(self):
        self.assertFalse(
            self.decide(
                Mention(
                    occupant_id="stable-alice", unknown_modifiers=("{urn:custom}quiet",)
                )
            ).notify
        )

    def test_json_round_trip(self):
        mentions = (
            Mention(
                jid=JID.from_string("room@example.test/Alice"),
                begin=0,
                end=5,
                noping=True,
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
