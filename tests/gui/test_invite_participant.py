# SPDX-FileCopyrightText: Contributors to Gajim <https://gajim.org/>
#
# SPDX-License-Identifier: GPL-3.0-only

import unittest
from functools import partial
from types import SimpleNamespace
from unittest.mock import MagicMock
from unittest.mock import patch

from gi.repository import Gio
from gi.repository import GLib
from nbxmpp.const import Affiliation
from nbxmpp.const import InviteType
from nbxmpp.const import Role
from nbxmpp.protocol import JID

from gajim.common import app
from gajim.common.modules.contacts import BareContact
from gajim.common.modules.contacts import GroupchatContact
from gajim.common.modules.contacts import GroupchatOfflineParticipant
from gajim.common.modules.contacts import GroupchatParticipant
from gajim.common.modules.muc import AffiliationManager
from gajim.common.modules.muc import MUC

from gajim.gtk.chat_stack import ChatStack
from gajim.gtk.const import MAIN_WIN_ACTIONS
from gajim.gtk.menus import get_groupchat_participant_menu
from gajim.gtk.structs import MucInviteParticipantParam


class TestInviteParticipant(unittest.TestCase):
    def setUp(self) -> None:
        self.room_jid = JID.from_string("room@conference.example.org")
        self.invitee = JID.from_string("alice@example.org")
        self.params = MucInviteParticipantParam("test", self.room_jid, self.invitee)

        self.self_contact = MagicMock(spec=GroupchatParticipant)
        self.self_contact.affiliation = Affiliation.OWNER
        self.self_contact.role = Role.MODERATOR

        self.room = MagicMock(spec=GroupchatContact)
        self.room.account = "test"
        self.room.jid = self.room_jid
        self.room.is_joined = True
        self.room.get_self.return_value = self.self_contact
        self.room.get_participants.return_value = []
        self.room.get_disco.return_value.muc_is_members_only = True
        self.self_contact.room = self.room

        self.stack = MagicMock(spec=ChatStack)
        self.stack._current_contact = self.room
        self.stack._chat_control = MagicMock()
        self.stack._banner_box = MagicMock()
        self.stack.get_visible_child_name.return_value = "controls"
        self.stack._invite_participant.side_effect = partial(
            ChatStack._invite_participant,  # pyright: ignore[reportPrivateUsage]
            self.stack,
        )

        self.affiliations = AffiliationManager(MagicMock())
        self.affiliations.change_user_affiliation(
            self.room_jid, Affiliation.ADMIN, self.invitee
        )
        self.muc = MagicMock(spec=MUC)
        self.muc._log = MagicMock()
        self.muc.set_affiliation = MagicMock()
        self.muc._muc_affiliations = self.affiliations
        self.muc._mucs = {self.room_jid: SimpleNamespace(password=None)}
        self.muc._get_contact.return_value = self.room
        self.muc.get_affiliations.side_effect = self.affiliations.get_users
        self.muc.invite.side_effect = partial(MUC.invite, self.muc)

        self.client = MagicMock()
        self.contacts = MagicMock()
        self.contacts.get_contact.return_value = MagicMock(spec=BareContact)
        self.contacts.get_contact.return_value.name = "Alice"
        self.client.get_module.side_effect = {
            "MUC": self.muc,
            "Contacts": self.contacts,
        }.__getitem__

        self.connected = self.enterContext(
            patch.object(app, "account_is_connected", return_value=True)
        )
        self.enterContext(patch.object(app, "get_client", return_value=self.client))
        self.enterContext(patch.object(app, "settings", MagicMock()))

    def _activate(self, params: MucInviteParticipantParam | None = None) -> None:
        action = Gio.SimpleAction.new(
            "muc-invite-participant", GLib.VariantType.new("a{sv}")
        )
        ChatStack._on_action(  # pyright: ignore[reportPrivateUsage]
            self.stack, action, (params or self.params).to_variant()
        )

    def _assert_no_invitation(self) -> None:
        self.muc.invite.assert_not_called()
        self.muc._nbxmpp.assert_not_called()
        self.muc.set_affiliation.assert_not_called()

    def test_action_registration(self) -> None:
        self.assertIn(("muc-invite-participant", "a{sv}", False), MAIN_WIN_ACTIONS)
        window = MagicMock()
        with patch.object(app, "window", window):
            ChatStack._on_register_actions(  # pyright: ignore[reportPrivateUsage]
                self.stack, MagicMock()
            )
        window.lookup_action.assert_any_call("muc-invite-participant")

    def test_action_requires_connection_and_joined_room(self) -> None:
        for connected, joined in (
            (False, False),
            (False, True),
            (True, False),
            (True, True),
        ):
            with self.subTest(connected=connected, joined=joined):
                self.connected.return_value = connected
                self.room.is_joined = joined
                actions = {name: MagicMock() for name, *_rest in MAIN_WIN_ACTIONS}
                window = MagicMock()
                window.get_action.side_effect = actions.__getitem__
                with patch.object(app, "window", window):
                    ChatStack._update_group_chat_actions(  # pyright: ignore[reportPrivateUsage]
                        self.stack, self.room
                    )
                actions["muc-invite-participant"].set_enabled.assert_called_once_with(
                    connected and joined
                )

    def test_menu_uses_known_address_not_display_name(self) -> None:
        for contact_type in (GroupchatOfflineParticipant, GroupchatParticipant):
            for real_jid in (self.invitee, None):
                with self.subTest(contact_type=contact_type, real_jid=real_jid):
                    participant = MagicMock(spec=contact_type)
                    participant.name = "bob@example.org"
                    participant.jid = self.room_jid.new_with(resource="Alice")
                    participant.room = self.room
                    participant.real_jid = real_jid
                    participant.affiliation = Affiliation.ADMIN
                    participant.role = Role.NONE
                    participant.is_available = False
                    participant.is_blocked = False
                    participant.occupant_id = None
                    participant.get_real_contact.return_value = None
                    menu = get_groupchat_participant_menu(
                        "test", self.self_contact, participant
                    )
                    invite_targets: list[MucInviteParticipantParam] = []
                    for position in range(menu.get_n_items()):
                        action = menu.get_item_attribute_value(position, "action", None)
                        if (
                            action is None
                            or action.get_string() != "win.muc-invite-participant"
                        ):
                            continue
                        label = menu.get_item_attribute_value(position, "label", None)
                        self.assertIsNotNone(label)
                        assert label is not None
                        self.assertEqual(label.get_string(), "Invite")
                        target = menu.get_item_attribute_value(position, "target", None)
                        assert target is not None
                        invite_targets.append(
                            MucInviteParticipantParam.from_variant(target)
                        )
                    self.assertEqual(
                        invite_targets,
                        [MucInviteParticipantParam("test", self.room_jid, real_jid)],
                    )

    def test_missing_address_only_adds_local_message(self) -> None:
        self._activate(MucInviteParticipantParam("test", self.room_jid, None))
        self._assert_no_invitation()
        self.stack._chat_control.add_info_message.assert_called_once_with(
            "Cannot invite this participant: their XMPP address is not available."
        )

    def test_present_participant_is_not_reinvited(self) -> None:
        participant = MagicMock(spec=GroupchatParticipant)
        participant.real_jid = self.invitee.new_with(resource="other-client")
        self.room.get_participants.return_value = [participant]
        self._activate()
        self._assert_no_invitation()
        self.stack._chat_control.add_info_message.assert_called_once_with(
            "This participant is already in the group chat."
        )

    def test_anonymous_participants_do_not_hide_offline_member(self) -> None:
        participant = MagicMock(spec=GroupchatParticipant)
        participant.real_jid = None
        self.room.get_participants.return_value = [participant]
        self._activate()
        self.muc.invite.assert_called_once_with(self.room_jid, self.invitee)

    def test_invitation_preserves_existing_affiliation(self) -> None:
        for affiliation in (Affiliation.MEMBER, Affiliation.ADMIN, Affiliation.OWNER):
            with self.subTest(affiliation=affiliation):
                self.affiliations.change_user_affiliation(
                    self.room_jid, affiliation, self.invitee
                )
                self.muc.reset_mock()
                self._activate()
                self.muc.invite.assert_called_once_with(self.room_jid, self.invitee)
                self.muc._nbxmpp.return_value.invite.assert_called_once_with(
                    self.room_jid, self.invitee, None, None, False, InviteType.DIRECT
                )
                self.muc.set_affiliation.assert_not_called()
                self.assertEqual(
                    self.affiliations.get_user_affiliation(self.room_jid, self.invitee),
                    affiliation.value,
                )

    def test_member_uses_existing_mediated_invitation(self) -> None:
        self.self_contact.affiliation = Affiliation.MEMBER
        self._activate()
        self.muc._nbxmpp.return_value.invite.assert_called_once_with(
            self.room_jid, self.invitee, None, None, False, InviteType.MEDIATED
        )
        self.muc.set_affiliation.assert_not_called()

    def test_public_room_uses_existing_direct_invitation(self) -> None:
        self.room.get_disco.return_value.muc_is_members_only = False
        self._activate()
        self.muc._nbxmpp.return_value.invite.assert_called_once_with(
            self.room_jid, self.invitee, None, None, False, InviteType.DIRECT
        )

    def test_invitation_preserves_room_password(self) -> None:
        password = self.id()
        self.muc._mucs[self.room_jid].password = password
        self._activate()
        self.muc._nbxmpp.return_value.invite.assert_called_once_with(
            self.room_jid,
            self.invitee,
            password,
            None,
            False,
            InviteType.DIRECT,
        )

    def test_invitation_uses_bare_address(self) -> None:
        self._activate(
            MucInviteParticipantParam(
                "test", self.room_jid, self.invitee.new_with(resource="old-client")
            )
        )
        self.muc.invite.assert_called_once_with(self.room_jid, self.invitee)

    def test_success_only_adds_local_status(self) -> None:
        self._activate()
        self.contacts.get_contact.assert_called_once_with(self.invitee)
        self.stack._chat_control.add_info_message.assert_called_once_with(
            "Invitation sent to Alice"
        )
        self.client.send_message.assert_not_called()

    def test_revoked_or_banned_members_are_not_reinstated(self) -> None:
        for affiliation in (Affiliation.NONE, Affiliation.OUTCAST):
            with self.subTest(affiliation=affiliation):
                self.affiliations.change_user_affiliation(
                    self.room_jid, affiliation, self.invitee
                )
                self.stack._chat_control.reset_mock()
                self._activate()
                self._assert_no_invitation()
                self.stack._chat_control.add_info_message.assert_called_once_with(
                    "This participant is not listed as a member of the group chat."
                )

    def test_unknown_membership_does_not_grant_access(self) -> None:
        self.muc.get_affiliations.return_value = {}
        self.muc.get_affiliations.side_effect = None
        self._activate()
        self._assert_no_invitation()

        self.stack._chat_control.add_info_message.assert_called_once_with(
            "This participant is not listed as a member of the group chat."
        )

    def test_same_nickname_does_not_retarget_invitation(self) -> None:
        participant = MagicMock(spec=GroupchatParticipant)
        participant.name = "Alice"
        participant.real_jid = JID.from_string("bob@example.org")
        self.room.get_participants.return_value = [participant]
        self._activate()
        self.muc.invite.assert_called_once_with(self.room_jid, self.invitee)

    def test_disconnected_account_does_not_send(self) -> None:
        self.connected.return_value = False
        self._activate()
        self._assert_no_invitation()

    def test_room_left_after_opening_menu_does_not_send(self) -> None:
        self.room.is_joined = False
        self._activate()
        self._assert_no_invitation()

    def test_switching_rooms_does_not_retarget_invitation(self) -> None:
        self.room.jid = JID.from_string("other@conference.example.org")
        self._activate()
        self._assert_no_invitation()
        self.stack._chat_control.add_info_message.assert_not_called()

    def test_switching_accounts_does_not_retarget_invitation(self) -> None:
        self.room.account = "other"
        self._activate()
        self._assert_no_invitation()
        self.stack._chat_control.add_info_message.assert_not_called()

    def test_no_active_room_does_not_send(self) -> None:
        self.stack._current_contact = None
        self._activate()
        self._assert_no_invitation()

    def test_function_page_does_not_send(self) -> None:
        self.stack.get_visible_child_name.return_value = "function"
        self._activate()
        self._assert_no_invitation()


if __name__ == "__main__":
    unittest.main()
