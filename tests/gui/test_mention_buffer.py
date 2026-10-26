# SPDX-FileCopyrightText: Contributors to Gajim <https://gajim.org/>
#
# SPDX-License-Identifier: GPL-3.0-only

import dataclasses
import unittest
from unittest.mock import Mock
from unittest.mock import patch

from gi.repository import GtkSource
from nbxmpp.structs import Mention

from gajim.gtk.mentions import MentionBuffer
from gajim.gtk.message_input import MessageInputTextView


class MentionBufferTest(unittest.TestCase):
    def setUp(self):
        self.exception_hook = self.enterContext(patch("sys.excepthook"))
        self.buffer = GtkSource.Buffer()
        self.tracker = MentionBuffer(self.buffer)
        self.buffer.begin_user_action()
        self.buffer.insert_at_cursor("Alice")
        self.alice = Mention(occupant_id="alice", begin=0, end=5)
        self.tracker.set_mentions((self.alice,))
        self.buffer.end_user_action()

    def tearDown(self):
        self.tracker.close()
        self.exception_hook.assert_not_called()

    def test_prefix_insert_undo_redo(self):
        self.buffer.begin_user_action()
        self.buffer.insert(self.buffer.get_start_iter(), "Hello ")
        self.buffer.end_user_action()
        self.assertEqual(self.tracker.get_mentions(), (self.alice.shifted(6),))
        self.buffer.undo()
        self.assertEqual(self.tracker.get_mentions(), (self.alice,))
        self.buffer.redo()
        self.assertEqual(self.tracker.get_mentions(), (self.alice.shifted(6),))

    def test_edit_inside_invalidates_and_undo_restores(self):
        self.buffer.begin_user_action()
        self.buffer.delete(
            self.buffer.get_iter_at_offset(1), self.buffer.get_iter_at_offset(2)
        )
        self.buffer.end_user_action()
        self.assertEqual(self.tracker.get_mentions(), ())
        self.buffer.undo()
        self.assertEqual(self.tracker.get_mentions(), (self.alice,))
        self.buffer.redo()
        self.assertEqual(self.tracker.get_mentions(), ())

    def test_same_name_different_identity(self):
        self.buffer.begin_user_action()
        self.buffer.delete(*self.buffer.get_bounds())
        self.buffer.insert_at_cursor("Alice")
        other = dataclasses.replace(self.alice, occupant_id="other-alice")
        self.tracker.set_mentions((other,))
        self.buffer.end_user_action()
        self.assertEqual(self.tracker.get_mentions(), (other,))
        self.buffer.undo()
        self.assertEqual(self.tracker.get_mentions(), (self.alice,))
        self.buffer.redo()
        self.assertEqual(self.tracker.get_mentions(), (other,))

    def test_coalesced_typing_preserves_identity(self):
        for char in " world":
            self.buffer.insert_at_cursor(char)
        self.assertEqual(self.tracker.get_mentions(), (self.alice,))
        self.buffer.undo()
        self.assertEqual(self.tracker.get_mentions(), (self.alice,))

    def test_no_ping_and_remove_are_undoable_without_changing_text(self):
        self.buffer.place_cursor(self.buffer.get_iter_at_offset(3))
        self.tracker.change_at_cursor()
        self.assertTrue(self.tracker.get_mentions()[0].noping)
        self.assertTrue(self.tracker.restore_annotation(redo=False))
        self.assertFalse(self.tracker.get_mentions()[0].noping)
        self.assertTrue(self.tracker.restore_annotation(redo=True))
        self.assertTrue(self.tracker.get_mentions()[0].noping)
        self.tracker.change_at_cursor(remove=True)
        self.assertEqual(self.tracker.get_mentions(), ())
        self.assertEqual(self.buffer.get_text(*self.buffer.get_bounds(), True), "Alice")

    def test_plain_paste_is_not_a_mention(self):
        buffer = GtkSource.Buffer()
        tracker = MentionBuffer(buffer)
        buffer.insert_at_cursor("Alice")
        self.assertEqual(tracker.get_mentions(), ())
        tracker.close()

    def test_unicode_prefix_uses_characters_not_utf8_bytes(self):
        self.buffer.begin_user_action()
        self.buffer.insert(self.buffer.get_start_iter(), "\U0001f642 e\u0301 ")
        self.buffer.end_user_action()
        self.assertEqual(self.tracker.get_mentions(), (self.alice.shifted(5),))
        self.buffer.undo()
        self.assertEqual(self.tracker.get_mentions(), (self.alice,))

    def test_replacing_selection_does_not_reassign_identity(self):
        self.buffer.begin_user_action()
        self.buffer.delete(*self.buffer.get_bounds())
        self.buffer.insert_at_cursor("Bob")
        self.buffer.end_user_action()
        self.assertEqual(self.tracker.get_mentions(), ())
        self.buffer.undo()
        self.assertEqual(self.tracker.get_mentions(), (self.alice,))

    def test_clearing_message_cannot_leak_hidden_recipients_to_next_message(self):
        hidden = Mention(occupant_id="hidden-alice")
        self.tracker.set_mentions((hidden,))
        self.buffer.begin_user_action()
        self.buffer.delete(*self.buffer.get_bounds())
        self.buffer.end_user_action()
        self.assertEqual(self.tracker.get_mentions(), ())
        self.buffer.begin_user_action()
        self.buffer.insert_at_cursor("new message")
        self.buffer.end_user_action()
        self.assertEqual(self.tracker.get_mentions(), ())
        self.buffer.undo()
        self.buffer.undo()
        self.assertEqual(self.tracker.get_mentions(), (hidden,))

    def test_remove_all_includes_hidden_mentions_and_is_undoable(self):
        hidden = Mention(occupant_id="hidden-alice")
        self.tracker.set_mentions((self.alice, hidden))
        self.tracker.remove_all()
        self.assertEqual(self.tracker.get_mentions(), ())
        self.assertEqual(self.buffer.get_text(*self.buffer.get_bounds(), True), "Alice")
        self.assertTrue(self.tracker.restore_annotation(redo=False))
        self.assertEqual(self.tracker.get_mentions(), (self.alice, hidden))

    def test_native_gtk_actions_use_annotation_history(self):
        buffer = GtkSource.Buffer()
        # Construct the actual text-view GType without an account or application.
        view = MessageInputTextView.__new__(MessageInputTextView)
        GtkSource.View.__init__(view, buffer=buffer)
        view._contact = Mock()  # pyright: ignore[reportPrivateUsage]
        manager = Mock()
        view._text_buffer_manager = manager  # pyright: ignore[reportPrivateUsage]
        tracker = MentionBuffer(buffer, view.update_history_actions)
        manager.get_mention_buffer.return_value = tracker
        try:
            buffer.begin_user_action()
            buffer.insert_at_cursor("Alice")
            tracker.set_mentions((self.alice,))
            buffer.end_user_action()
            buffer.place_cursor(buffer.get_iter_at_offset(2))
            tracker.change_at_cursor()
            self.assertTrue(tracker.get_mentions()[0].noping)
            self.assertTrue(view.activate_action("text.undo", None))
            self.assertFalse(tracker.get_mentions()[0].noping)
            self.assertTrue(view.activate_action("text.redo", None))
            self.assertTrue(tracker.get_mentions()[0].noping)
            self.assertEqual(buffer.get_text(*buffer.get_bounds(), True), "Alice")
        finally:
            tracker.close()
