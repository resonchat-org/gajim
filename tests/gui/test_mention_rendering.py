# SPDX-FileCopyrightText: Contributors to Gajim <https://gajim.org/>
#
# SPDX-License-Identifier: GPL-3.0-only

import unittest
from unittest.mock import Mock

from gi.repository import Gtk
from nbxmpp.namespaces import Namespace
from nbxmpp.protocol import JID
from nbxmpp.structs import Mention

from gajim.common import app
from gajim.common.emoji import EmojiData
from gajim.common.modules.contacts import GroupchatContact
from gajim.common.settings import Settings

from gajim.gtk.conversation.message_widget import MessageWidget
from gajim.gtk.mentions import MentionsButton


def labels(widget: Gtk.Widget) -> list[Gtk.Label]:
    result: list[Gtk.Label] = []
    if isinstance(widget, Gtk.Label):
        result.append(widget)
    child = widget.get_first_child()
    while child is not None:
        result.extend(labels(child))
        child = child.get_next_sibling()
    return result


class MentionRenderingTest(unittest.TestCase):
    def setUp(self) -> None:
        EmojiData.init()
        self.settings = app.settings
        app.settings = Settings(in_memory=True)
        app.settings.init()

    def tearDown(self) -> None:
        app.settings.shutdown()
        app.settings = self.settings

    def test_unicode_ranges_are_converted_to_pango_bytes(self) -> None:
        text = "\U0001f642 A\u0308lice \u0645\u0631\u062d\u0628\u0627"
        mention = Mention(occupant_id="alice", begin=2, end=8)
        widget = MessageWidget("test")
        widget.add_with_styling(text, mentions=(mention,))
        label = labels(widget)[0]
        self.assertEqual(label.get_text(), text)
        attributes = label.get_attributes()
        assert attributes is not None
        ranges = [(a.start_index, a.end_index) for a in attributes.get_attributes()]
        self.assertIn((len(text[:2].encode()), len(text[:8].encode())), ranges)

    def test_quote_ranges_follow_removed_prefixes(self) -> None:
        widget = MessageWidget("test")
        widget.add_with_styling(
            "> Alice", mentions=(Mention(occupant_id="alice", begin=2, end=7),)
        )
        label = labels(widget)[0]
        self.assertEqual(label.get_text(), "Alice")
        attributes = label.get_attributes()
        assert attributes is not None
        self.assertIn(
            (0, 5), [(a.start_index, a.end_index) for a in attributes.get_attributes()]
        )

    def test_hidden_targets_remain_inspectable(self) -> None:
        button = MentionsButton(
            (Mention(occupant_id="alice", noping=True),), "hello", Mock()
        )
        popover = button.get_popover()
        assert popover is not None
        self.assertTrue(any("alice" in label.get_text() for label in labels(popover)))

    def _target_label(self, mention: Mention, text: str = "") -> Gtk.Label:
        button = MentionsButton((mention,), text, Mock())
        popover = button.get_popover()
        assert popover is not None
        scroll = popover.get_child()
        assert isinstance(scroll, Gtk.ScrolledWindow)
        self.assertTrue(scroll.get_propagate_natural_width())
        return labels(popover)[0]

    def test_known_groups_have_readable_labels(self) -> None:
        for group, expected in (
            ("channel", "Everyone in the Group Chat"),
            ("moderators", "Moderators"),
            ("participants", "Participants"),
            ("visitors", "Visitors"),
            ("owner", "Owners"),
            ("admin", "Administrators"),
            ("member", "Members"),
            ("none", "Unaffiliated Participants"),
        ):
            with self.subTest(group=group):
                target = Namespace.MENTIONS + "#" + group
                label = self._target_label(Mention(group=target))
                self.assertEqual(label.get_text(), expected)
                self.assertEqual(label.get_tooltip_text(), target)
                self.assertNotIn(Namespace.MENTIONS, label.get_text())

    def test_active_channel_has_its_own_label(self) -> None:
        for group, expected in (
            ("channel", "Active Participants"),
            ("moderators", "Moderators (Active Participants Only)"),
            ("future", "Unknown Group (Active Participants Only)"),
        ):
            with self.subTest(group=group):
                target = Namespace.MENTIONS + "#" + group
                label = self._target_label(Mention(group=target, active=True))
                self.assertEqual(label.get_text(), expected)
                self.assertEqual(label.get_tooltip_text(), target)

    def test_group_scope_is_visible_and_preserved_in_tooltip(self) -> None:
        for group, uri, expected in (
            (
                "channel",
                "xmpp:other@conference.example.test",
                "Everyone in the Group Chat (other@conference.example.test)",
            ),
            ("server", "xmpp:example.test", "Users on Server (example.test)"),
            (
                "hats",
                "https://example.test/hats/support",
                "Participants with Hat (https://example.test/hats/support)",
            ),
        ):
            with self.subTest(group=group):
                target = Namespace.MENTIONS + "#" + group
                label = self._target_label(Mention(group=target, uri=uri))
                self.assertEqual(label.get_text(), expected)
                self.assertEqual(label.get_tooltip_text(), target + "\n" + uri)

    def test_group_range_does_not_disguise_its_audience(self) -> None:
        mention = Mention(group=Namespace.MENTIONS + "#channel", begin=0, end=5)
        label = self._target_label(mention, "Alice")
        self.assertEqual(label.get_text(), "Everyone in the Group Chat")
        self.assertEqual(label.get_tooltip_text(), mention.group)

    def test_unknown_group_is_not_guessed_from_its_suffix(self) -> None:
        for target in ("urn:example:mentions#channel", Namespace.MENTIONS + "#future"):
            with self.subTest(target=target):
                label = self._target_label(
                    Mention(group=target, begin=0, end=5), "Alice"
                )
                self.assertEqual(label.get_text(), "Unknown Group")
                self.assertEqual(label.get_tooltip_text(), target)

    def test_group_modifiers_are_still_visible(self) -> None:
        target = Namespace.MENTIONS + "#channel"
        label = self._target_label(
            Mention(
                group=target,
                active=True,
                noping=True,
                unknown_modifiers=("{urn:example:modifiers}future",),
            )
        )
        self.assertEqual(
            label.get_text(),
            "Active Participants (Without Notification, Unsupported Modifier)",
        )
        self.assertEqual(label.get_tooltip_text(), target)

    def test_individual_range_and_jid_keep_identity_tooltips(self) -> None:
        for mention, target in (
            (Mention(occupant_id="stable-alice", begin=0, end=5), "stable-alice"),
            (
                Mention(jid=JID.from_string("alice@example.test"), begin=0, end=5),
                "alice@example.test",
            ),
        ):
            with self.subTest(target=target):
                label = self._target_label(mention, "Alice")
                self.assertEqual(label.get_text(), "Alice")
                self.assertEqual(label.get_tooltip_text(), target)

    def test_individual_without_range_resolves_participant(self) -> None:
        contact = Mock(spec=GroupchatContact)
        contact.get_occupant.return_value.name = "Alice"
        button = MentionsButton((Mention(occupant_id="stable-alice"),), "", contact)
        popover = button.get_popover()
        assert popover is not None
        label = labels(popover)[0]
        self.assertEqual(label.get_text(), "Alice")
        self.assertEqual(label.get_tooltip_text(), "stable-alice")
