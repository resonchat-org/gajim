# SPDX-FileCopyrightText: Contributors to Gajim <https://gajim.org/>
#
# SPDX-License-Identifier: GPL-3.0-only

from __future__ import annotations

import unittest
from datetime import datetime
from datetime import UTC

from nbxmpp.protocol import JID
from nbxmpp.structs import EncryptionData

from gajim.common import app
from gajim.common.const import Trust
from gajim.common.modules.message_util import breaks_pq_binding
from gajim.common.settings import Settings
from gajim.common.storage.archive import models as mod
from gajim.common.storage.archive.const import ChatDirection
from gajim.common.storage.archive.const import MessageState
from gajim.common.storage.archive.const import MessageType
from gajim.common.storage.archive.storage import MessageArchiveStorage

PQ = "PQ-OMEMO2"


class PqBindingTest(unittest.TestCase):
    def setUp(self) -> None:
        app.settings = Settings(in_memory=True)
        app.settings.init()
        app.settings.add_account("testacc1")
        app.settings.set_account_setting("testacc1", "address", "user@domain.org")
        self._archive = MessageArchiveStorage(in_memory=True)
        self._archive.init()
        app.storage.archive = self._archive
        self._account = "testacc1"
        self._remote_jid = JID.from_string("remote@jid.org")

    def tearDown(self) -> None:
        self._archive.shutdown()
        app.settings = None

    def _insert(
        self,
        message_id: str,
        encryption: mod.Encryption | None,
        *,
        m_type: MessageType = MessageType.CHAT,
        occupant_id: str | None = None,
        resource: str = "res",
    ) -> None:
        timestamp = datetime.fromtimestamp(0, UTC)
        occupant = None
        if occupant_id is not None:
            occupant = mod.Occupant(
                account_=self._account,
                remote_jid_=self._remote_jid,
                id=occupant_id,
                updated_at=timestamp,
            )
        self._archive.insert_object(
            mod.Message(
                account_=self._account,
                remote_jid_=self._remote_jid,
                type=m_type,
                direction=ChatDirection.INCOMING,
                state=MessageState.ACKNOWLEDGED,
                timestamp=timestamp,
                resource=resource,
                text="hi",
                id=message_id,
                encryption_=encryption,
                occupant_=occupant,
            )
        )

    def _breaks(self, message_id: str, encrypted: EncryptionData | None) -> bool:
        return breaks_pq_binding(
            self._account,
            self._remote_jid,
            ChatDirection.INCOMING,
            message_id,
            encrypted,
        )

    def test_pq_message_needs_pq_from_same_key(self) -> None:
        self._insert("m1", mod.Encryption(protocol=PQ, key="aa", trust=1))
        self.assertTrue(self._breaks("m1", None))
        other = EncryptionData(protocol="OMEMO", key="aa", trust=Trust.VERIFIED)
        self.assertTrue(self._breaks("m1", other))
        wrong = EncryptionData(protocol=PQ, key="bb", trust=Trust.VERIFIED)
        self.assertTrue(self._breaks("m1", wrong))
        same = EncryptionData(protocol=PQ, key="aa", trust=Trust.VERIFIED)
        self.assertFalse(self._breaks("m1", same))

    def test_injected_duplicate_id_does_not_bypass(self) -> None:
        self._insert("m2", mod.Encryption(protocol=PQ, key="aa", trust=1))
        self._insert("m2", None)
        self.assertTrue(self._breaks("m2", None))

    def test_unencrypted_original_is_unrestricted(self) -> None:
        self._insert("m3", None)
        self.assertFalse(self._breaks("m3", None))
        self.assertFalse(self._breaks("missing", None))

    def test_muc_binding_uses_the_original_senders_identity(self) -> None:
        for identified in (True, False):
            with self.subTest(identified=identified):
                message_id = f"shared-{identified}"
                for nick, encryption in (
                    ("alice", mod.Encryption(protocol=PQ, key="aa", trust=1)),
                    ("bob", None),
                ):
                    self._insert(
                        message_id,
                        encryption,
                        m_type=MessageType.GROUPCHAT,
                        occupant_id=nick if identified else None,
                        resource=nick,
                    )
                for nick in ("alice", "bob"):
                    self.assertEqual(
                        breaks_pq_binding(
                            self._account,
                            self._remote_jid,
                            ChatDirection.INCOMING,
                            message_id,
                            None,
                            occupant_id=nick if identified else None,
                            resource=nick,
                        ),
                        nick == "alice",
                    )


if __name__ == "__main__":
    unittest.main()
