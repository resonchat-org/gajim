# SPDX-FileCopyrightText: Contributors to Gajim <https://gajim.org/>
#
# SPDX-License-Identifier: GPL-3.0-only

from typing import Any

import unittest
from unittest.mock import Mock
from unittest.mock import patch

from gi.repository import Gtk
from nbxmpp.const import Role
from nbxmpp.modules.mentions import MAX_MENTIONS
from nbxmpp.modules.mentions import MentionPermissions
from nbxmpp.protocol import JID
from nbxmpp.structs import Mention

from gajim.common import app
from gajim.common.modules.contacts import BareContact
from gajim.common.modules.contacts import ContactSettings as ContactSettingsStore
from gajim.common.modules.contacts import GroupchatContact
from gajim.common.modules.contacts import GroupChatSettings as GroupChatSettingsStore
from gajim.common.settings import Settings

from gajim.gtk.alert import AlertDialog
from gajim.gtk.chat_stack import ChatStack
from gajim.gtk.contact_settings import ContactSettings
from gajim.gtk.groupchat_settings import GroupChatSettings
from gajim.gtk.settings import SwitchSetting


class MentionConsentTest(unittest.TestCase):
    def setUp(self) -> None:
        exception_hook = self.enterContext(patch("sys.excepthook"))
        self.addCleanup(exception_hook.assert_not_called)
        settings = Settings(in_memory=True)
        settings.init()
        settings.add_account("test")
        self.enterContext(patch.object(app, "settings", settings))
        self.addCleanup(settings.shutdown)
        self.enterContext(patch.object(app, "window", Mock()))
        self.enterContext(patch.object(app, "account_is_connected", return_value=True))
        self.client = Mock()
        self.muc = Mock()
        self.muc.get_mention_permissions.return_value = None
        self.omemo = Mock()
        self.omemo.check_send_preconditions.return_value = True
        contacts = Mock()
        contacts.get_contact.return_value.muc_context = "public"
        self.client.get_module.side_effect = {
            "MUC": self.muc,
            "OMEMO": self.omemo,
            "Chatstate": Mock(),
            "Contacts": contacts,
        }.__getitem__
        self.enterContext(patch.object(app, "get_client", return_value=self.client))

        self.contact = Mock(spec=GroupchatContact)
        self.contact.account = "test"
        self.contact.jid = JID.from_string("room@example.test")
        self.contact.name = "Test Room"
        self.contact.type_string = "groupchat"
        self.contact.settings = GroupChatSettingsStore("test", self.contact.jid)
        self.contact.settings.set("encryption", "OMEMO")
        self.contact.is_joined = True
        self.contact.get_self.return_value.role = Role.PARTICIPANT
        self.mentions = (Mention(occupant_id="alice", begin=0, end=5),)
        self.stack = Mock()
        self.stack._current_contact = self.contact
        self.stack.check_send_preconditons.side_effect = lambda: (
            ChatStack.check_send_preconditons(self.stack)
        )

        def send_message() -> None:
            ChatStack._on_send_message(self.stack)  # pyright: ignore[reportPrivateUsage]

        self.stack._on_send_message.side_effect = send_message
        self.box = self.stack._message_action_box
        self.box.get_text.return_value = "Alice"
        self.box.get_mentions.return_value = self.mentions
        self.box.get_correction_id.return_value = None
        self.box.get_message_reply.return_value = None
        self.box.get_seclabel.return_value = None
        self.box.get_open_graph_data.return_value = None

        def reset() -> None:
            self.box.get_text.return_value = ""
            self.box.get_mentions.return_value = ()

        self.box.reset_state_after_send.side_effect = reset
        self.parent = Gtk.Window()
        self.addCleanup(self.parent.destroy)
        self.dialogs: list[AlertDialog] = []

        def show_dialog(heading: str, body: str, **kwargs: Any) -> AlertDialog:
            dialog = AlertDialog(heading, body, parent=self.parent, **kwargs)
            self.dialogs.append(dialog)
            self.addCleanup(dialog.force_close)
            return dialog

        self.alert = self.enterContext(
            patch("gajim.gtk.chat_stack.AlertDialog", side_effect=show_dialog)
        )
        self.information = self.enterContext(
            patch("gajim.gtk.chat_stack.InformationAlertDialog")
        )

    def ask(self) -> AlertDialog:
        self.stack._on_send_message()
        self.client.send_message.assert_not_called()
        self.box.reset_state_after_send.assert_not_called()
        self.assertFalse(self.contact.settings.get("send_omemo_mentions"))
        return self.dialogs[-1]

    def test_no_is_the_default_and_close_response(self) -> None:
        dialog = self.ask()
        self.assertEqual(dialog.get_default_response(), "no")
        self.assertEqual(dialog.get_close_response(), "no")
        self.assertEqual(dialog.get_response_label("yes"), "_Yes")
        self.assertIn("message stays encrypted", dialog.get_body())
        self.assertIn("mentioned identities are not", dialog.get_body())
        self.assertIn("Test Room", dialog.get_body())
        self.assertIn("future messages", dialog.get_body())
        dialog.emit("response", "no")
        self.assertFalse(self.contact.settings.get("send_omemo_mentions"))
        self.assertEqual(self.box.get_text(), "Alice")
        self.assertEqual(self.box.get_mentions(), self.mentions)
        self.client.send_message.assert_not_called()

    def test_closing_the_dialog_does_not_grant_consent(self) -> None:
        self.ask().force_close()
        self.assertFalse(self.contact.settings.get("send_omemo_mentions"))
        self.client.send_message.assert_not_called()
        self.box.reset_state_after_send.assert_not_called()

    def test_yes_persists_for_this_room_only_and_retries_once(self) -> None:
        self.ask().emit("response", "yes")
        self.assertTrue(self.contact.settings.get("send_omemo_mentions"))
        self.assertEqual(self.contact.settings.get("encryption"), "OMEMO")
        other = GroupChatSettingsStore("test", JID.from_string("other@example.test"))
        self.assertFalse(other.get("send_omemo_mentions"))
        self.client.send_message.assert_called_once()
        message = self.client.send_message.call_args.args[0]
        self.assertIs(message.contact, self.contact)
        self.assertEqual(message.get_text(), "Alice")
        self.assertEqual(message.mentions, self.mentions)
        self.omemo.check_send_preconditions.assert_called_once_with(self.contact)
        self.box.reset_state_after_send.assert_called_once()
        self.alert.assert_called_once()

    def test_existing_consent_does_not_prompt_again(self) -> None:
        self.contact.settings.set("send_omemo_mentions", True)
        self.stack._on_send_message()
        self.alert.assert_not_called()
        self.client.send_message.assert_called_once()

    def test_retry_still_requires_omemo_trust(self) -> None:
        dialog = self.ask()
        self.omemo.check_send_preconditions.return_value = False
        dialog.emit("response", "yes")
        self.client.send_message.assert_not_called()
        self.box.reset_state_after_send.assert_not_called()

    def test_retry_still_obeys_room_permissions(self) -> None:
        dialog = self.ask()
        self.muc.get_mention_permissions.return_value = MentionPermissions(0, ())
        dialog.emit("response", "yes")
        self.client.send_message.assert_not_called()
        self.box.reset_state_after_send.assert_not_called()
        self.information.assert_called_once()

    def test_changed_conversation_does_not_send(self) -> None:
        dialog = self.ask()
        self.stack._current_contact = Mock(spec=GroupchatContact)
        dialog.emit("response", "yes")
        self.client.send_message.assert_not_called()
        self.box.reset_state_after_send.assert_not_called()

    def test_changed_draft_is_not_sent(self) -> None:
        for getter, value in (
            ("get_text", "Another message"),
            ("get_mentions", ()),
            ("get_correction_id", "another-message"),
            ("get_message_reply", Mock()),
        ):
            with self.subTest(getter=getter):
                self.contact.settings.set("send_omemo_mentions", False)
                method = getattr(self.box, getter)
                before = method.return_value
                dialog = self.ask()
                method.return_value = value
                dialog.emit("response", "yes")
                self.client.send_message.assert_not_called()
                self.box.reset_state_after_send.assert_not_called()
                method.return_value = before

    def test_leaving_room_while_dialog_is_open_does_not_send(self) -> None:
        dialog = self.ask()
        self.contact.is_joined = False
        dialog.emit("response", "yes")
        self.client.send_message.assert_not_called()

    def test_changed_encryption_cannot_send_plaintext(self) -> None:
        dialog = self.ask()
        self.contact.settings.set("encryption", "")
        dialog.emit("response", "yes")
        self.client.send_message.assert_not_called()

    def test_no_mentions_does_not_prompt(self) -> None:
        self.box.get_mentions.return_value = ()
        self.stack._on_send_message()
        self.alert.assert_not_called()
        self.client.send_message.assert_called_once()

    def test_too_many_mentions_does_not_offer_consent(self) -> None:
        self.box.get_mentions.return_value = self.mentions * (MAX_MENTIONS + 1)
        self.stack._on_send_message()
        self.alert.assert_not_called()
        self.client.send_message.assert_not_called()

    def test_group_setting_is_visible_and_can_revoke_consent(self) -> None:
        group = GroupChatSettings("test", self.contact.jid)
        row = group.get_setting("send_omemo_mentions")
        assert isinstance(row, SwitchSetting)
        self.assertIn("identities", row.get_subtitle() or "")
        row.switch.set_active(True)
        self.assertTrue(self.contact.settings.get("send_omemo_mentions"))
        row.switch.set_active(False)
        self.assertFalse(self.contact.settings.get("send_omemo_mentions"))

    def test_contact_setting_is_available_and_scoped(self) -> None:
        contact = Mock(spec=BareContact)
        contact.account = "test"
        contact.jid = JID.from_string("alice@example.test")
        contact.name = "Alice"
        contact.type_string = "chat"
        contact.settings = ContactSettingsStore("test", contact.jid)
        contact.settings.set("encryption", "OMEMO")
        self.contact = contact
        self.stack._current_contact = contact
        self.ask().emit("response", "yes")
        group = ContactSettings("test", contact.jid)
        row = group.get_setting("send_omemo_mentions")
        assert isinstance(row, SwitchSetting)
        self.assertTrue(row.switch.get_active())
        row.switch.set_active(False)
        self.assertFalse(contact.settings.get("send_omemo_mentions"))
        self.client.send_message.assert_called_once()


if __name__ == "__main__":
    unittest.main()
