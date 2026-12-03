# SPDX-FileCopyrightText: Contributors to Gajim <https://gajim.org/>
#
# SPDX-License-Identifier: GPL-3.0-only

import unittest
from unittest.mock import Mock
from unittest.mock import patch

from gajim.common import app
from gajim.common.modules.contacts import GroupchatContact

from gajim.gtk.chat_list_row import ChatListRow


class MentionUnreadTest(unittest.TestCase):
    def test_explicit_mention_updates_global_unread_count_in_a_silent_room(
        self,
    ) -> None:
        row = Mock(spec=ChatListRow)
        row.contact = Mock(spec=GroupchatContact)
        row.contact.nickname = "Alice"
        row.contact.can_notify.return_value = False
        row.account = "test"
        row.jid = "room@example.test"
        row.message_id = "message-1"
        row.timestamp = 1.0
        row.workspace_id = "workspace"
        row._unread_count = 0
        row._displayed_unread_count = 0
        row._needs_muc_highlight = False
        row._unread_counter = Mock()
        row._ui = Mock()

        def get_unread_count(include_silent: bool) -> int:
            return ChatListRow.get_unread_count(row, include_silent)

        def update_unread_counter() -> None:
            ChatListRow._update_unread_counter(row)  # pyright: ignore[reportPrivateUsage]

        row.get_unread_count.side_effect = get_unread_count
        row._update_unread_counter.side_effect = update_unread_counter
        message = Mock()

        with (
            patch.object(app, "storage", Mock()),
            patch(
                "gajim.gtk.chat_list_row.message_has_mention", return_value=True
            ) as has_mention,
        ):
            ChatListRow.add_unread(row, message)
            has_mention.assert_called_once_with(message, row.contact)
            row._unread_counter.update.assert_called_once_with("workspace", 1)
            self.assertTrue(row._needs_muc_highlight)
            row._ui.mention_indicator.set_visible.assert_called_once_with(True)

            ChatListRow.reset_unread(row)
            self.assertEqual(
                row._unread_counter.update.call_args.args, ("workspace", -1)
            )
            self.assertEqual(row._displayed_unread_count, 0)
