# SPDX-FileCopyrightText: Contributors to Gajim <https://gajim.org/>
#
# SPDX-License-Identifier: GPL-3.0-only

import unittest
from unittest.mock import Mock

from nbxmpp.modules.dataforms import extend_form
from nbxmpp.modules.mentions import parse_permissions
from nbxmpp.protocol import JID
from nbxmpp.protocol import Message
from nbxmpp.simplexml import Node
from nbxmpp.structs import MessageProperties
from nbxmpp.structs import MucConfigResult

from gajim.common.modules.muc import MUC


class MentionPermissionsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.room = JID.from_string("room@example.test")
        self.module = Mock(spec=MUC)
        self.module._mucs = {self.room: Mock()}
        self.form = Node(
            node="""<x xmlns='jabber:x:data' type='result'>
          <field var='FORM_TYPE'><value>urn:xmpp:mentions:0</value></field>
          <field var='mentions#count'><value>3</value></field>
          <field var='mentions#individual'><value>participants</value></field>
          <field var='mentions#channel'><value>moderators</value></field>
        </x>"""
        )
        self.module._mention_forms = {self.room: self.form}
        self.module._mention_permissions = {self.room: parse_permissions(self.form)}
        self.module._mention_requests = set()
        self.module._mention_refresh = set()

    def update(self, sender: JID, value: str = "1") -> None:
        form = Node(
            node=f"""<x xmlns='jabber:x:data' type='result'>
          <field var='FORM_TYPE'><value>urn:xmpp:mentions:0</value></field>
          <field var='mentions#count'><value>{value}</value></field>
        </x>"""
        )
        properties = MessageProperties(JID.from_string("alice@example.test"))
        properties.from_ = sender
        properties.forms = [form]
        MUC._on_mention_permissions(self.module, Mock(), Message(), properties)  # pyright: ignore[reportPrivateUsage]

    def test_partial_broadcast_preserves_unchanged_permissions(self) -> None:
        self.update(self.room)
        permissions = self.module._mention_permissions[self.room]
        self.assertEqual(permissions.count, 1)
        self.assertEqual(dict(permissions.roles)["individual"], "participants")
        self.assertEqual(dict(permissions.roles)["channel"], "moderators")

    def test_occupant_and_other_room_cannot_change_permissions(self) -> None:
        self.update(self.room.new_with(resource="Mallory"))
        self.update(JID.from_string("other@example.test"))
        self.assertEqual(self.module._mention_permissions[self.room].count, 3)

    def test_invalid_update_leaves_last_valid_policy(self) -> None:
        self.update(self.room, "-1")
        self.assertEqual(self.module._mention_permissions[self.room].count, 3)

    def test_missing_initial_form_requests_full_policy(self) -> None:
        self.module._mention_forms.clear()
        self.update(self.room)
        self.module.request_mention_permissions.assert_called_once_with(self.room)

    def test_broadcast_cannot_be_undone_by_an_older_iq_snapshot(self) -> None:
        self.module._mention_requests.add(self.room)
        self.update(self.room)
        self.assertEqual(self.module._mention_permissions[self.room].count, 1)
        task = Mock()
        task.get_user_data.return_value = self.room
        task.finish.return_value = MucConfigResult(
            jid=self.room, form=extend_form(self.form)
        )
        MUC._on_mention_permissions_received(self.module, task)  # pyright: ignore[reportPrivateUsage]
        self.assertNotIn(self.room, self.module._mention_permissions)
        self.assertNotIn(self.room, self.module._mention_refresh)
        self.module.request_mention_permissions.assert_called_once_with(self.room)
