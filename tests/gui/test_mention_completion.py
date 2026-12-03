# SPDX-FileCopyrightText: Contributors to Gajim <https://gajim.org/>
#
# SPDX-License-Identifier: GPL-3.0-only

import unittest
from unittest.mock import Mock
from unittest.mock import patch

from nbxmpp.const import Role
from nbxmpp.namespaces import Namespace
from nbxmpp.protocol import JID

from gajim.common import app
from gajim.common.modules.contacts import GroupchatContact
from gajim.common.modules.contacts import GroupchatOfflineParticipant
from gajim.common.modules.contacts import GroupchatParticipant

from gajim.gtk.completion.nickname import NicknameCompletionListItem
from gajim.gtk.completion.nickname import NicknameCompletionProvider
from gajim.gtk.message_input import MessageInputTextView


class MentionCompletionTest(unittest.TestCase):
    def setUp(self) -> None:
        self.enterContext(patch.object(app, "storage", app.Storage()))
        self.client = Mock()
        self.client.jid = JID.from_string("alice@example.test")
        self.window = Mock()
        self.window.get_scale_factor.return_value = 1
        self.contact = Mock(spec=GroupchatContact)
        self.contact.account = "test"
        self.contact.jid = JID.from_string("room@example.test")
        self.contact.get_disco.return_value.features = {Namespace.OCCUPANT_ID}
        self.contact.get_disco.return_value.muc_is_nonanonymous = False
        self.contact.get_offline_members.return_value = []
        self.contact.get_self.return_value.role = Role.PARTICIPANT
        participant = Mock(spec=GroupchatParticipant)
        participant.name = "Alice"
        participant.jid = JID.from_string("room@example.test/Alice")
        participant.occupant_id = "stable-alice"
        participant.is_available = True
        participant.hats = None
        participant.get_avatar.return_value = None
        self.participant = participant
        self.contact.get_participants.return_value = [participant]
        self.enterContext(patch.object(app, "get_client", return_value=self.client))
        self.enterContext(patch.object(app, "window", self.window))
        archive = Mock()
        archive.get_recent_muc_nicks.return_value = []
        self.archive = archive
        self.enterContext(patch.object(app.storage, "archive", archive))
        self.provider = NicknameCompletionProvider()

    def _offline_member(self, occupant_id: str) -> Mock:
        member = Mock(spec=GroupchatOfflineParticipant)
        member.name = "Alice"
        member.jid = JID.from_string("alice@example.test")
        member.occupant_id = occupant_id
        member.is_available = False
        member.get_avatar.return_value = None
        return member

    def _items(self, candidate: str = "@Ali") -> list[NicknameCompletionListItem]:
        self.assertTrue(self.provider.populate(candidate, self.contact))
        model, _ = self.provider.get_model()
        items: list[NicknameCompletionListItem] = []
        for position in range(model.get_n_items()):
            item = model.get_item(position)
            assert isinstance(item, NicknameCompletionListItem)
            items.append(item)
        return items

    def test_recent_departed_member_is_offered_once(self) -> None:
        self.participant.is_available = False
        self.contact.get_participants.return_value = []
        self.archive.get_recent_muc_nicks.return_value = ["Alice"]
        self.contact.get_resource.return_value = self.participant
        member = self._offline_member("stable-alice")
        self.contact.get_offline_members.return_value = [member]

        items = self._items()
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].occupant_id, "stable-alice")
        self.assertEqual(items[0].jid, "")
        member.get_avatar.assert_not_called()
        self.assertIsNone(items[0].avatar)
        self.assertTrue(member.get_avatar.call_args.kwargs["add_show"])

    def test_recent_nickname_without_identity_does_not_duplicate_offline_member(
        self,
    ) -> None:
        self.participant.is_available = False
        self.participant.occupant_id = None
        self.contact.get_participants.return_value = []
        self.archive.get_recent_muc_nicks.return_value = ["Alice"]
        self.contact.get_resource.return_value = self.participant
        self.contact.get_offline_members.return_value = [
            self._offline_member("stable-alice")
        ]

        items = self._items()
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].occupant_id, "stable-alice")
        self.assertEqual(items[0].jid, "")

    def test_distinct_identities_with_same_nickname_are_not_merged(self) -> None:
        self.contact.get_offline_members.return_value = [
            self._offline_member("another-alice")
        ]

        items = self._items()
        self.assertEqual(len(items), 2)
        self.assertEqual(
            [item.occupant_id for item in items], ["stable-alice", "another-alice"]
        )
        self.assertEqual(items[1].jid, "")

    def test_current_identity_replaces_a_recent_old_nickname(self) -> None:
        previous = Mock(spec=GroupchatParticipant)
        previous.name = "Former Alice"
        previous.jid = JID.from_string("room@example.test/Former Alice")
        previous.occupant_id = "stable-alice"
        previous.is_available = False
        previous.get_avatar.return_value = None
        self.archive.get_recent_muc_nicks.return_value = ["Former Alice"]
        self.contact.get_resource.return_value = previous

        items = self._items()
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].nickname, "Alice")
        self.assertEqual(items[0].occupant_id, "stable-alice")
        self.assertEqual(items[0].jid, "room@example.test/Alice")

    def test_leave_and_rejoin_refreshes_one_identity(self) -> None:
        self.archive.get_recent_muc_nicks.return_value = ["Alice"]
        self.contact.get_resource.return_value = self.participant
        self.assertEqual(len(self._items()), 1)

        self.participant.is_available = False
        self.contact.get_participants.return_value = []
        self.contact.get_offline_members.return_value = [
            self._offline_member("stable-alice")
        ]
        items = self._items()
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].jid, "")

        self.participant.is_available = True
        self.contact.get_participants.return_value = [self.participant]
        self.contact.get_offline_members.return_value = []
        items = self._items()
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].jid, "room@example.test/Alice")

    def test_recent_departed_visitor_remains_available_with_offline_indicator(
        self,
    ) -> None:
        self.participant.is_available = False
        self.contact.get_participants.return_value = []
        self.archive.get_recent_muc_nicks.return_value = ["Alice"]
        self.contact.get_resource.return_value = self.participant

        items = self._items()
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].occupant_id, "stable-alice")
        self.participant.get_avatar.assert_not_called()
        self.assertIsNone(items[0].avatar)
        self.assertTrue(self.participant.get_avatar.call_args.kwargs["add_show"])

    def test_group_completion_has_a_casefolded_sort_key_without_an_avatar(self) -> None:
        items = self._items("@everyone")
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].nickname_cmp, "@everyone")
        self.assertEqual(items[0].group, Namespace.MENTIONS + "#channel")
        self.assertIsNone(items[0].avatar)
        self.participant.get_avatar.assert_not_called()

    def test_prefix_matches_sort_before_substring_matches(self) -> None:
        other = self._offline_member("other-alice")
        other.name = "Another Alice"
        self.contact.get_offline_members.return_value = [other]

        items = self._items("@aLI")
        self.assertEqual([item.nickname for item in items], ["Alice", "Another Alice"])
        self.assertEqual(items[0].nickname_cmp, "alice")

    def test_completion_carries_identity_not_only_spelling(self) -> None:
        self.assertTrue(self.provider.populate("@Ali", self.contact))
        model, _ = self.provider.get_model()
        item = model.get_item(0)
        assert item is not None
        self.assertEqual(item.occupant_id, "stable-alice")

    def test_group_suggestions_do_not_use_legacy_permission_forms(self) -> None:
        self.assertTrue(self.provider.populate("@everyone", self.contact))
        self.assertTrue(self.provider.populate("@everyone", self.contact))
        self.client.get_module.assert_not_called()

    def test_semi_anonymous_room_does_not_offer_server_mention(self) -> None:
        self.assertFalse(self.provider.populate("@server", self.contact))

    def test_missing_occupant_id_is_not_a_jid_fallback(self) -> None:
        view = Mock(spec=MessageInputTextView)
        view._contact = self.contact
        view.get_mentions.return_value = ()
        MessageInputTextView._add_mention(  # pyright: ignore[reportPrivateUsage]
            view, "Alice", "", "room@example.test/Alice", 0
        )
        view.set_mentions.assert_not_called()

    def test_plain_room_jid_never_creates_a_new_format_mention(self) -> None:
        view = Mock(spec=MessageInputTextView)
        view._contact = self.contact
        view.get_mentions.return_value = ()
        self.contact.get_disco.return_value.features = set()
        MessageInputTextView._add_mention(  # pyright: ignore[reportPrivateUsage]
            view, "Alice", "stable-alice", "room@example.test/Alice", 0
        )
        view.set_mentions.assert_not_called()

    def test_completion_uses_plural_affiliation_type(self) -> None:
        items = self._items("@owners")
        self.assertEqual(items[0].group, Namespace.MENTIONS + "#owners")

    def test_server_mention_is_absent_also_in_nonanonymous_rooms(self) -> None:
        self.contact.get_disco.return_value.muc_is_nonanonymous = True
        self.assertFalse(self.provider.populate("@server", self.contact))
