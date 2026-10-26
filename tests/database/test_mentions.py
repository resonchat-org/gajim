# SPDX-FileCopyrightText: Contributors to Gajim <https://gajim.org/>
#
# SPDX-License-Identifier: GPL-3.0-only

import unittest
from datetime import datetime
from datetime import UTC
from pathlib import Path
from tempfile import TemporaryDirectory

import sqlalchemy as sa
from nbxmpp.protocol import JID
from nbxmpp.structs import Mention as MentionData

from gajim.common import app
from gajim.common.const import Draft
from gajim.common.mentions import deserialize_mentions
from gajim.common.mentions import serialize_mentions
from gajim.common.settings import Settings
from gajim.common.storage.archive import migration
from gajim.common.storage.archive import models as mod
from gajim.common.storage.archive.const import ChatDirection
from gajim.common.storage.archive.const import MessageState
from gajim.common.storage.archive.const import MessageType
from gajim.common.storage.archive.storage import MessageArchiveStorage


class MentionsArchiveTest(unittest.TestCase):
    def setUp(self):
        self.previous_settings = app.settings
        app.settings = Settings(in_memory=True)
        app.settings.init()
        app.settings.add_account("test")
        app.settings.set_account_setting("test", "address", "alice@example.test")
        self.archive = MessageArchiveStorage(in_memory=True)
        self.archive.init()
        self.room = JID.from_string("room@example.test")

    def tearDown(self):
        self.archive.shutdown()
        app.settings.shutdown()
        app.settings = self.previous_settings

    def message(self):
        return mod.Message(
            account_="test",
            remote_jid_=self.room,
            type=MessageType.GROUPCHAT,
            direction=ChatDirection.INCOMING,
            timestamp=datetime.now(UTC),
            state=MessageState.ACKNOWLEDGED,
            id="test-id",
            text="Hello Alice",
            resource="Bob",
        )

    def test_round_trip_and_wire_count(self):
        original = MentionData(occupant_id="alice", begin=6, end=11, noping=True)
        message = self.message()
        message.mention_count = 3
        message.mentions = [mod.Mention.from_nbxmpp(original)]
        pk = self.archive.insert_object(message)
        loaded = self.archive.get_message_with_pk(pk)
        assert loaded is not None
        data = loaded.get_mentions()
        assert data is not None
        self.assertEqual(data.mentions, (original,))
        self.assertEqual(data.count, 3)

    def test_no_metadata_is_distinct_from_invalid_metadata(self):
        message = self.message()
        self.assertIsNone(message.get_mentions())
        message.mention_count = 1
        pk = self.archive.insert_object(message)
        loaded = self.archive.get_message_with_pk(pk)
        assert loaded is not None
        data = loaded.get_mentions()
        assert data is not None
        self.assertEqual(data.mentions, ())

    def test_old_and_new_drafts(self):
        mention = MentionData(occupant_id="alice", begin=0, end=5)
        for draft in (
            Draft("Alice", None),
            Draft("Alice", None, serialize_mentions((mention,))),
        ):
            self.archive.set_contact_value("test", self.room, "draft", draft)
            loaded = self.archive.get_contact_value("test", self.room, "draft")
            assert loaded is not None
            self.assertEqual(loaded, draft)
            self.assertEqual(
                deserialize_mentions(loaded.mentions),
                (mention,) if draft.mentions else (),
            )

    def test_correction_targets_are_eagerly_loaded(self):
        original = self.message()
        original.id = "original"
        original_pk = self.archive.insert_object(original)
        corrected = self.message()
        corrected.id = "correction"
        corrected.correction_id = "original"
        corrected.mention_count = 1
        corrected.mentions = [mod.Mention(occupant_id="alice", begin=6, end=11)]
        self.archive.insert_object(corrected)
        loaded = self.archive.get_message_with_pk(original_pk)
        assert loaded is not None
        last = loaded.get_last_correction()
        assert last is not None
        data = last.get_mentions()
        assert data is not None
        self.assertEqual(data.mentions[0].occupant_id, "alice")

    def test_migration_from_previous_schema(self):
        old_pk = self.archive.insert_object(self.message())
        engine = self.archive.get_engine()
        with engine.begin() as conn:
            mod.Base.metadata.tables["mention"].drop(conn)
            conn.execute(sa.text("ALTER TABLE message DROP COLUMN mention_count"))
        migration.run(self.archive, 20)
        self.assertEqual(self.archive.get_user_version(), 21)
        old_message = self.archive.get_message_with_pk(old_pk)
        assert old_message is not None
        self.assertEqual(old_message.text, "Hello Alice")
        self.assertIsNone(old_message.get_mentions())
        self.test_round_trip_and_wire_count()

    def test_metadata_survives_closing_and_reopening_archive(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "archive.db"
            archive = MessageArchiveStorage(path=path)
            archive.init()
            message = self.message()
            message.mention_count = 1
            message.mentions = [mod.Mention(occupant_id="alice", noping=True)]
            pk = archive.insert_object(message)
            archive.shutdown()
            reopened = MessageArchiveStorage(path=path)
            reopened.init()
            try:
                loaded = reopened.get_message_with_pk(pk)
                assert loaded is not None
                data = loaded.get_mentions()
                assert data is not None
                self.assertEqual(
                    data.mentions, (MentionData(occupant_id="alice", noping=True),)
                )
            finally:
                reopened.shutdown()
