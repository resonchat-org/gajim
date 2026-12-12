# SPDX-FileCopyrightText: Contributors to ResonChat
#
# SPDX-License-Identifier: AGPL-3.0-only

from __future__ import annotations

import logging
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path

from omemo_pq.const import OMEMOTrust
from omemo_pq.memory_store import InMemoryPQStore
from omemo_pq.session_manager import OMEMOPQSessionManager

from gajim.common import app
from gajim.common.settings import Settings
from gajim.common.storage.omemo_pq import OMEMOPQStorage

ACCOUNT = "testacc1"

V1_SCHEMA = """
    CREATE TABLE secret (
        device_id INTEGER, public_key BLOB, private_key BLOB,
        pq_public BLOB, pq_keypair BLOB);
    CREATE TABLE identities (
        _id INTEGER PRIMARY KEY AUTOINCREMENT, recipient_id TEXT,
        public_key BLOB, trust INTEGER, timestamp INTEGER,
        active INTEGER DEFAULT 1, device_id INTEGER DEFAULT 0,
        shown INTEGER DEFAULT 0);
    CREATE UNIQUE INDEX public_key_index ON identities (public_key, recipient_id);
    CREATE TABLE pq_pins (
        recipient_id TEXT, public_key BLOB, pq_identity BLOB UNIQUE,
        UNIQUE(recipient_id, public_key));
    CREATE TABLE prekeys (
        _id INTEGER PRIMARY KEY AUTOINCREMENT, prekey_id INTEGER UNIQUE,
        public BLOB, record BLOB);
    CREATE TABLE signed_prekeys (
        _id INTEGER PRIMARY KEY AUTOINCREMENT, prekey_id INTEGER UNIQUE,
        public BLOB, signature BLOB, record BLOB, timestamp INTEGER);
    CREATE TABLE kem_prekeys (
        id INTEGER PRIMARY KEY, public BLOB, signature BLOB, record BLOB,
        last_resort INTEGER DEFAULT 0);
    CREATE TABLE sessions (
        _id INTEGER PRIMARY KEY AUTOINCREMENT, recipient_id TEXT,
        device_id INTEGER, record BLOB, timestamp INTEGER,
        active INTEGER DEFAULT 1, UNIQUE(recipient_id, device_id));
    CREATE TABLE last_resort_replay (
        kem_id INTEGER, spk_id INTEGER, base_key BLOB,
        UNIQUE(kem_id, spk_id, base_key));
    PRAGMA user_version=1;
"""


def _schema(path: Path) -> dict[str, object]:
    con = sqlite3.connect(path)
    tables = [
        row[0]
        for row in con.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' "
            "AND name NOT LIKE 'sqlite_%' ORDER BY name"
        )
    ]
    schema: dict[str, object] = {}
    for table in tables:
        columns = [row[1:] for row in con.execute(f"PRAGMA table_info({table})")]
        indexes = sorted(
            (
                unique,
                tuple(r[2] for r in con.execute(f"PRAGMA index_info('{name}')")),
            )
            for _seq, name, unique, *_rest in con.execute(f"PRAGMA index_list({table})")
        )
        schema[table] = (columns, indexes)
    schema["user_version"] = con.execute("PRAGMA user_version").fetchone()[0]
    con.close()
    return schema


class OMEMOPQStorageTest(unittest.TestCase):
    def setUp(self) -> None:
        app.settings = Settings(in_memory=True)
        app.settings.init()
        app.settings.add_account(ACCOUNT)
        self._dir = tempfile.TemporaryDirectory()
        self._log = logging.LoggerAdapter(logging.getLogger("test"), {})

    def tearDown(self) -> None:
        self._dir.cleanup()

    def _path(self, name: str = "pq.db") -> Path:
        return Path(self._dir.name) / name

    def _storage(self, name: str = "pq.db") -> OMEMOPQStorage:
        return OMEMOPQStorage(ACCOUNT, self._path(name), self._log)  # type: ignore[arg-type]

    def _v1_db(self) -> Path:
        path = self._path("v1.db")
        con = sqlite3.connect(path)
        con.executescript(V1_SCHEMA)
        con.execute("INSERT INTO prekeys (prekey_id) VALUES (40)")
        con.execute("INSERT INTO kem_prekeys (id) VALUES (7)")
        con.execute("INSERT INTO pq_pins VALUES ('a@ex', x'01', x'aa')")
        con.commit()
        con.close()
        return path

    def test_migration_matches_fresh_schema(self) -> None:
        self._storage()
        self._v1_db()
        self._storage("v1.db")
        self.assertEqual(_schema(self._path("v1.db")), _schema(self._path()))

    def test_migration_keeps_pins_and_skips_used_key_ids(self) -> None:
        self._v1_db()
        storage = self._storage("v1.db")
        self.assertEqual(storage.get_pinned_pq_identity("a@ex", b"\x01"), b"\xaa")
        # The global pq_identity UNIQUE is gone.
        storage.pin_pq_identity_if_absent("b@ex", b"\x02", b"\xaa")
        self.assertGreater(storage.allocate_pre_key_ids(1), 40)
        first = storage.allocate_kem_pre_key_ids(2)
        self.assertGreater(first, 7)
        self.assertEqual(storage.allocate_kem_pre_key_ids(1), first + 2)

    def test_key_ids_survive_consumption(self) -> None:
        storage = self._storage()
        start = storage.allocate_pre_key_ids(3)
        storage.store_pre_key(start + 2, b"p", b"r")
        storage.remove_pre_key(start + 2)
        self.assertEqual(self._storage().allocate_pre_key_ids(1), start + 3)

    def test_prekey_cleanup_returns_only_removed_ids(self) -> None:
        storage = self._storage()
        for key_id in (1, 2):
            storage.store_signed_pre_key(key_id, b"p", b"s", b"r", 0)
            storage.store_kem_pre_key(key_id, b"p", b"s", b"r", last_resort=True)
        storage.store_kem_pre_key(3, b"p", b"s", b"r", last_resort=False)
        cutoff = int(time.time()) + 1

        self.assertEqual(storage.remove_old_signed_pre_keys(cutoff), [1])
        self.assertEqual(storage.remove_old_last_resort_kem_keys(cutoff), [1])
        self.assertEqual(storage.get_current_signed_pre_key_id(), 2)
        self.assertEqual(storage.load_kem_signed_pre_key()[0], 2)
        self.assertEqual(storage.get_kem_pre_key_count(), 1)

    def test_interrupted_initialization_preserves_identity(self) -> None:
        source = InMemoryPQStore()
        OMEMOPQSessionManager("alice@ex", source)
        storage = self._storage()
        storage.set_our_identity(
            source.get_our_device_id(),
            source.get_identity_public(),
            source.get_identity_private(),
            source.get_pq_public(),
            source.get_pq_keypair(),
        )

        recovered = OMEMOPQSessionManager("alice@ex", self._storage())
        bundle = recovered.get_bundle()

        self.assertEqual(bundle.device_id, source.get_our_device_id())
        self.assertEqual(bundle.ik, source.get_identity_public())
        self.assertEqual(bundle.pq_ik, source.get_pq_public())
        self.assertTrue(bundle.otpks)
        self.assertTrue(bundle.kem_otpks)
        peer = OMEMOPQSessionManager("bob@ex", InMemoryPQStore())
        peer.build_session("alice@ex", bundle)

    def test_pin_is_kept_until_replaced(self) -> None:
        storage = self._storage()
        self.assertEqual(
            storage.pin_pq_identity_if_absent("a@ex", b"\x01", b"\xaa"), b"\xaa"
        )
        self.assertEqual(
            storage.pin_pq_identity_if_absent("a@ex", b"\x01", b"\xbb"), b"\xaa"
        )
        storage.replace_pq_identity_pin("a@ex", b"\x01", b"\xbb")
        self.assertEqual(storage.get_pinned_pq_identity("a@ex", b"\x01"), b"\xbb")
        storage.delete_identity("a@ex", b"\x01")
        self.assertIsNone(storage.get_pinned_pq_identity("a@ex", b"\x01"))

    def test_blind_trust_before_verification(self) -> None:
        app.settings.set_account_setting(ACCOUNT, "omemo_pq_blind_trust", True)
        storage = self._storage()
        storage.save_identity("a@ex", b"\x01")
        self.assertEqual(
            storage.get_trust_for_identity("a@ex", b"\x01"), OMEMOTrust.BLIND
        )
        storage.set_trust("a@ex", b"\x01", OMEMOTrust.VERIFIED)
        storage.save_identity("a@ex", b"\x02")
        self.assertEqual(
            storage.get_trust_for_identity("a@ex", b"\x02"), OMEMOTrust.UNDECIDED
        )
        # An undecided device (e.g. a replaced identity key) does not end it.
        storage.set_trust("b@ex", b"\x03", OMEMOTrust.UNDECIDED)
        storage.save_identity("b@ex", b"\x05")
        self.assertEqual(
            storage.get_trust_for_identity("b@ex", b"\x05"), OMEMOTrust.BLIND
        )
        storage.set_trust("b@ex", b"\x05", OMEMOTrust.UNTRUSTED)
        storage.save_identity("b@ex", b"\x06")
        self.assertEqual(
            storage.get_trust_for_identity("b@ex", b"\x06"), OMEMOTrust.UNDECIDED
        )

        app.settings.set_account_setting(ACCOUNT, "omemo_pq_blind_trust", False)
        storage.save_identity("c@ex", b"\x04")
        self.assertEqual(
            storage.get_trust_for_identity("c@ex", b"\x04"), OMEMOTrust.UNDECIDED
        )

    def test_sessions_and_trust_survive_restart(self) -> None:
        app.settings.set_account_setting(ACCOUNT, "omemo_pq_blind_trust", False)
        alice = OMEMOPQSessionManager("alice@ex", self._storage())
        bob = OMEMOPQSessionManager("bob@ex", InMemoryPQStore())
        bundle = bob.get_bundle()
        alice.build_session("bob@ex", bundle)
        self.assertFalse(alice._storage.is_trusted("bob@ex", bundle.device_id))
        alice.set_trust("bob@ex", bundle.ik, OMEMOTrust.VERIFIED)

        restarted = OMEMOPQSessionManager("alice@ex", self._storage())
        self.assertEqual(restarted.get_our_device(), alice.get_our_device())
        self.assertTrue(restarted._storage.is_trusted("bob@ex", bundle.device_id))
        [info] = restarted.get_identity_infos("bob@ex")
        self.assertEqual(info.device_id, bundle.device_id)
        self.assertEqual(info.pq_public_key, bundle.pq_ik)
        message = restarted.encrypt("bob@ex", "hi")
        assert message is not None
        self.assertEqual(bob.decrypt_message(message, "alice@ex").body, "hi")


if __name__ == "__main__":
    unittest.main()
