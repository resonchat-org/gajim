# SPDX-FileCopyrightText: Contributors to ResonChat
#
# SPDX-License-Identifier: AGPL-3.0-only

from __future__ import annotations

from typing import Any
from typing import NamedTuple
from typing import TYPE_CHECKING

import sqlite3
import time
from collections import namedtuple
from pathlib import Path

from omemo_pq import classical_fingerprint
from omemo_pq import hybrid_fingerprint
from omemo_pq import session_remote_identity
from omemo_pq.const import ML_KEM_1024_TAG
from omemo_pq.const import OMEMOTrust
from omemo_pq.store import PQStore
from omemo_pq.structs import IdentityInfo

from gajim.common import app

if TYPE_CHECKING:
    from gajim.common.modules.util import LogAdapter


class OMEMOPQStorage(PQStore):
    def __init__(self, account: str, db_path: Path, log: LogAdapter) -> None:
        self._log = log
        self._account = account
        self._con = sqlite3.connect(db_path, detect_types=sqlite3.PARSE_COLNAMES)
        self._con.row_factory = self._namedtuple_factory
        self.create_db()

        self._con.execute("PRAGMA secure_delete=1")
        self._con.execute("PRAGMA synchronous=NORMAL;")
        mode = self._con.execute("PRAGMA journal_mode;").fetchone()[0]

        # WAL is a persistent DB mode, don't override it if user has set it
        if mode != "wal":
            self._con.execute("PRAGMA journal_mode=MEMORY;")
        self._con.commit()

    def _is_blind_trust_enabled(self) -> bool:
        return app.settings.get_account_setting(self._account, "omemo_pq_blind_trust")

    @staticmethod
    def _namedtuple_factory(cursor: sqlite3.Cursor, row: tuple[Any, ...]) -> NamedTuple:
        fields: list[str] = []
        for col in cursor.description:
            if col[0] == "_id":
                fields.append("id")
            elif "strftime" in col[0]:
                fields.append("formatted_time")
            elif "MAX" in col[0] or "COUNT" in col[0]:
                col_name = col[0].replace("(", "_")
                col_name = col_name.replace(")", "")
                fields.append(col_name.lower())
            else:
                fields.append(col[0])
        return namedtuple("Row", fields)(*row)  # type: ignore

    def user_version(self) -> int:
        return self._con.execute("PRAGMA user_version").fetchone()[0]

    def create_db(self) -> None:
        if self.user_version() == 0:
            create_tables = """
                CREATE TABLE IF NOT EXISTS secret (
                    device_id INTEGER,
                    public_key BLOB,
                    private_key BLOB,
                    pq_public BLOB,
                    pq_keypair BLOB);

                CREATE TABLE IF NOT EXISTS identities (
                    _id INTEGER PRIMARY KEY AUTOINCREMENT,
                    recipient_id TEXT,
                    public_key BLOB,
                    trust INTEGER,
                    timestamp INTEGER,
                    active INTEGER DEFAULT 1,
                    device_id INTEGER DEFAULT 0,
                    shown INTEGER DEFAULT 0);

                CREATE UNIQUE INDEX IF NOT EXISTS
                    public_key_index ON identities (public_key, recipient_id);

                CREATE TABLE IF NOT EXISTS pq_pins (
                    recipient_id TEXT,
                    public_key BLOB,
                    pq_identity BLOB,
                    UNIQUE(recipient_id, public_key));

                CREATE TABLE IF NOT EXISTS prekeys (
                    _id INTEGER PRIMARY KEY AUTOINCREMENT,
                    prekey_id INTEGER UNIQUE,
                    public BLOB,
                    record BLOB);

                CREATE TABLE IF NOT EXISTS signed_prekeys (
                    _id INTEGER PRIMARY KEY AUTOINCREMENT,
                    prekey_id INTEGER UNIQUE,
                    public BLOB,
                    signature BLOB,
                    record BLOB,
                    timestamp INTEGER);

                CREATE TABLE IF NOT EXISTS kem_prekeys (
                    id INTEGER PRIMARY KEY,
                    public BLOB,
                    signature BLOB,
                    record BLOB,
                    last_resort INTEGER DEFAULT 0,
                    created INTEGER DEFAULT 0);

                CREATE TABLE IF NOT EXISTS key_counters (
                    name TEXT PRIMARY KEY,
                    value INTEGER);

                CREATE TABLE IF NOT EXISTS sessions (
                    _id INTEGER PRIMARY KEY AUTOINCREMENT,
                    recipient_id TEXT,
                    device_id INTEGER,
                    record BLOB,
                    timestamp INTEGER,
                    active INTEGER DEFAULT 1,
                    UNIQUE(recipient_id, device_id));

                CREATE TABLE IF NOT EXISTS last_resort_replay (
                    kem_id INTEGER,
                    spk_id INTEGER,
                    base_key BLOB,
                    UNIQUE(kem_id, spk_id, base_key));
                """

            create_db_sql = """
                BEGIN TRANSACTION;
                %s
                PRAGMA user_version=2;
                END TRANSACTION;
                """ % (create_tables)
            self._con.executescript(create_db_sql)

        if self.user_version() == 1:
            # Pins are per (jid, IK): a global UNIQUE on pq_identity let another
            # JID squat a contact's pq-ik so the genuine pin could never be set.
            # Key ids come from persistent counters: MAX(existing) reuses ids of
            # consumed keys. Consumed ids are gone, so leave a gap above MAX.
            self._con.executescript(
                """
                BEGIN TRANSACTION;
                CREATE TABLE pq_pins_new (
                    recipient_id TEXT,
                    public_key BLOB,
                    pq_identity BLOB,
                    UNIQUE(recipient_id, public_key));
                INSERT INTO pq_pins_new (recipient_id, public_key, pq_identity)
                    SELECT recipient_id, public_key, pq_identity FROM pq_pins;
                DROP TABLE pq_pins;
                ALTER TABLE pq_pins_new RENAME TO pq_pins;
                CREATE TABLE key_counters (
                    name TEXT PRIMARY KEY,
                    value INTEGER);
                INSERT INTO key_counters (name, value)
                    SELECT 'prekey', COALESCE(MAX(prekey_id), 0) + 1000 FROM prekeys;
                INSERT INTO key_counters (name, value)
                    SELECT 'kem', COALESCE(MAX(id), 0) + 1000 FROM kem_prekeys;
                ALTER TABLE kem_prekeys ADD COLUMN created INTEGER DEFAULT 0;
                UPDATE kem_prekeys SET created = CAST(strftime('%s', 'now') AS INTEGER);
                PRAGMA user_version=2;
                END TRANSACTION;
                """
            )

    # --- local identity ---

    def needs_init(self) -> bool:
        try:
            self.get_our_device_id()
        except AssertionError:
            return True
        return False

    def set_our_identity(
        self,
        device_id: int,
        identity_public: bytes,
        identity_private: bytes,
        pq_public: bytes,
        pq_keypair: bytes,
    ) -> None:
        query = "SELECT * FROM secret"
        result = self._con.execute(query).fetchone()
        if result is not None:
            self._log.error("Trying to save secret key into non-empty secret table")
            return

        query = """INSERT INTO secret(
                       device_id, public_key, private_key, pq_public, pq_keypair)
                   VALUES(?, ?, ?, ?, ?)"""
        self._con.execute(
            query,
            (device_id, identity_public, identity_private, pq_public, pq_keypair),
        )
        self._con.commit()

    def get_our_device_id(self) -> int:
        query = "SELECT device_id FROM secret LIMIT 1"
        result = self._con.execute(query).fetchone()
        assert result is not None
        return result.device_id

    def get_identity_public(self) -> bytes:
        query = "SELECT public_key FROM secret LIMIT 1"
        result = self._con.execute(query).fetchone()
        assert result is not None
        return result.public_key

    def get_identity_private(self) -> bytes:
        query = "SELECT private_key FROM secret LIMIT 1"
        result = self._con.execute(query).fetchone()
        assert result is not None
        return result.private_key

    def get_pq_public(self) -> bytes:
        query = "SELECT pq_public FROM secret LIMIT 1"
        result = self._con.execute(query).fetchone()
        assert result is not None
        return result.pq_public

    def get_pq_keypair(self) -> bytes:
        query = "SELECT pq_keypair FROM secret LIMIT 1"
        result = self._con.execute(query).fetchone()
        assert result is not None
        return result.pq_keypair

    # --- remote identities / trust / pins ---

    def save_identity(self, recipient_id: str, identity_key: bytes) -> None:
        if self.contains_identity(recipient_id, identity_key):
            return

        trust = self.get_default_trust(recipient_id)
        device_id = 0
        session = self._con.execute(
            """SELECT device_id FROM sessions
               WHERE recipient_id = ? AND active = 1
               ORDER BY _id DESC LIMIT 1""",
            (recipient_id,),
        ).fetchone()
        if session is not None:
            device_id = session.device_id

        query = """INSERT INTO identities
                   (recipient_id, public_key, trust, timestamp, active,
                    device_id, shown)
                   VALUES(?, ?, ?, ?, ?, ?, ?)"""
        self._con.execute(
            query,
            (
                recipient_id,
                identity_key,
                trust,
                None,
                1,
                device_id,
                1 if trust == OMEMOTrust.BLIND else 0,
            ),
        )
        self._con.commit()

    def contains_identity(self, recipient_id: str, identity_key: bytes) -> bool:
        query = """SELECT * FROM identities
                   WHERE recipient_id = ? AND public_key = ?"""
        result = self._con.execute(query, (recipient_id, identity_key)).fetchone()
        return result is not None

    def delete_identity(self, recipient_id: str, identity_key: bytes) -> None:
        query = """DELETE FROM identities
                   WHERE recipient_id = ? AND public_key = ?"""
        self._con.execute(query, (recipient_id, identity_key))
        query = """DELETE FROM pq_pins
                   WHERE recipient_id = ? AND public_key = ?"""
        self._con.execute(query, (recipient_id, identity_key))
        self._con.commit()

    def set_trust(
        self, recipient_id: str, identity_key: bytes, trust: OMEMOTrust
    ) -> None:
        self.save_identity(recipient_id, identity_key)
        query = """UPDATE identities SET trust = ?
                   WHERE public_key = ? AND recipient_id = ?"""
        self._con.execute(query, (trust, identity_key, recipient_id))
        self._con.commit()

    def get_trust_for_identity(
        self, recipient_id: str, identity_key: bytes
    ) -> OMEMOTrust | None:
        query = """SELECT trust FROM identities
                   WHERE recipient_id = ? AND public_key = ?"""
        result = self._con.execute(query, (recipient_id, identity_key)).fetchone()
        return OMEMOTrust(result.trust) if result is not None else None

    def is_trusted(self, recipient_id: str, device_id: int) -> bool:
        # Match classic OMEMO: session → remote IK → trust (not identities.device_id).
        record = self.load_session(recipient_id, device_id)
        if record is None:
            return False
        identity_key = session_remote_identity(record)
        if identity_key is None:
            return False
        return self.get_trust_for_identity(recipient_id, bytes(identity_key)) in (
            OMEMOTrust.VERIFIED,
            OMEMOTrust.BLIND,
        )

    def set_identity_last_seen(self, recipient_id: str, identity_key: bytes) -> None:
        self.save_identity(recipient_id, identity_key)
        timestamp = int(time.time())
        self._log.info("Set last seen for %s %s", recipient_id, timestamp)
        query = """UPDATE identities SET timestamp = ?
                   WHERE recipient_id = ? AND public_key = ?"""
        self._con.execute(query, (timestamp, recipient_id, identity_key))
        self._con.commit()

    def get_identity_infos(self, recipient_ids: str | list[str]) -> list[IdentityInfo]:
        if isinstance(recipient_ids, str):
            recipient_ids = [recipient_ids]

        query = """SELECT recipient_id,
                          public_key,
                          trust,
                          timestamp,
                          active,
                          device_id
                   FROM identities
                   WHERE recipient_id IN ({})""".format(
            ", ".join(["?"] * len(recipient_ids))
        )
        i_results = self._con.execute(query, recipient_ids).fetchall()

        query = """SELECT recipient_id,
                          device_id,
                          record,
                          active
                   FROM sessions WHERE recipient_id IN ({})""".format(
            ", ".join(["?"] * len(recipient_ids))
        )
        s_results = self._con.execute(query, recipient_ids).fetchall()

        # Map remote IK → session row (classic OMEMO join)
        sessions: dict[bytes, Any] = {}
        for s_result in s_results:
            ik = session_remote_identity(s_result.record)
            if ik is None:
                continue
            sessions[bytes(ik)] = s_result

        identity_infos: list[IdentityInfo] = []
        for i_result in i_results:
            session = sessions.get(i_result.public_key)
            if session is None:
                continue
            pq = self.get_pinned_pq_identity(i_result.recipient_id, i_result.public_key)
            info = IdentityInfo(
                active=bool(session.active),
                address=i_result.recipient_id,
                device_id=session.device_id,
                label=None,
                last_seen=float(i_result.timestamp)
                if i_result.timestamp is not None
                else None,
                public_key=i_result.public_key,
                pq_public_key=pq,
                trust=OMEMOTrust(i_result.trust),
                classical_fingerprint=classical_fingerprint(i_result.public_key),
                hybrid_fingerprint=(
                    hybrid_fingerprint(i_result.public_key, pq) if pq else None
                ),
            )
            identity_infos.append(info)

        return identity_infos

    def pin_pq_identity_if_absent(
        self, recipient_id: str, identity_key: bytes, pq_identity: bytes
    ) -> bytes:
        existing = self.get_pinned_pq_identity(recipient_id, identity_key)
        if existing is not None:
            return existing

        query = """INSERT INTO pq_pins (recipient_id, public_key, pq_identity)
                   VALUES(?, ?, ?)"""
        self._con.execute(query, (recipient_id, identity_key, pq_identity))
        self._con.commit()
        return pq_identity

    def get_pinned_pq_identity(
        self, recipient_id: str, identity_key: bytes
    ) -> bytes | None:
        query = """SELECT pq_identity FROM pq_pins
                   WHERE recipient_id = ? AND public_key = ?"""
        result = self._con.execute(query, (recipient_id, identity_key)).fetchone()
        return result.pq_identity if result is not None else None

    def replace_pq_identity_pin(
        self, recipient_id: str, identity_key: bytes, pq_identity: bytes
    ) -> None:
        self._con.execute(
            """DELETE FROM pq_pins
               WHERE recipient_id = ? AND public_key = ?""",
            (recipient_id, identity_key),
        )
        self._con.execute(
            """INSERT INTO pq_pins (recipient_id, public_key, pq_identity)
               VALUES(?, ?, ?)""",
            (recipient_id, identity_key, pq_identity),
        )
        self._con.commit()

    def get_default_trust(self, jid: str) -> OMEMOTrust:
        if not self._is_blind_trust_enabled():
            return OMEMOTrust.UNDECIDED

        # Blind trust ends once the user decided on a device, like legacy OMEMO.
        decided = self._con.execute(
            """SELECT trust FROM identities
               WHERE recipient_id = ? AND trust IN (?, ?) LIMIT 1""",
            (jid, OMEMOTrust.VERIFIED, OMEMOTrust.UNTRUSTED),
        ).fetchone()
        if decided is not None:
            return OMEMOTrust.UNDECIDED
        return OMEMOTrust.BLIND

    # --- EC prekeys ---

    def get_pre_key_count(self) -> int:
        query = "SELECT COUNT(prekey_id) FROM prekeys"
        return self._con.execute(query).fetchone().count_prekey_id

    def load_pending_pre_keys(self) -> list[tuple[int, bytes, bytes]]:
        query = "SELECT prekey_id, public, record FROM prekeys"
        results = self._con.execute(query).fetchall()
        return [(row.prekey_id, row.public, row.record) for row in results]

    def allocate_pre_key_ids(self, count: int) -> int:
        return self._allocate_ids("prekey", count)

    def _allocate_ids(self, name: str, count: int) -> int:
        row = self._con.execute(
            "SELECT value FROM key_counters WHERE name = ?", (name,)
        ).fetchone()
        last = row.value if row is not None else 0
        self._con.execute(
            "INSERT OR REPLACE INTO key_counters (name, value) VALUES(?, ?)",
            (name, last + count),
        )
        self._con.commit()
        return last + 1

    def store_pre_key(self, pre_key_id: int, public: bytes, record: bytes) -> None:
        query = "INSERT INTO prekeys (prekey_id, public, record) VALUES(?, ?, ?)"
        self._con.execute(query, (pre_key_id, public, record))
        self._con.commit()

    def remove_pre_key(self, pre_key_id: int) -> None:
        query = "DELETE FROM prekeys WHERE prekey_id = ?"
        self._con.execute(query, (pre_key_id,))
        self._con.commit()

    # --- signed prekey ---

    def load_signed_pre_key(self, signed_pre_key_id: int) -> tuple[bytes, bytes, bytes]:
        query = """SELECT public, signature, record FROM signed_prekeys
                   WHERE prekey_id = ?"""
        result = self._con.execute(query, (signed_pre_key_id,)).fetchone()
        if result is None:
            raise KeyError(f"No such signedprekeyrecord! {signed_pre_key_id}")
        return result.public, result.signature, result.record

    def store_signed_pre_key(
        self,
        signed_pre_key_id: int,
        public: bytes,
        signature: bytes,
        record: bytes,
        timestamp: int,
    ) -> None:
        query = """INSERT INTO signed_prekeys
                   (prekey_id, public, signature, record, timestamp)
                   VALUES(?, ?, ?, ?, ?)"""
        try:
            self._con.execute(
                query, (signed_pre_key_id, public, signature, record, timestamp)
            )
        except sqlite3.IntegrityError:
            query = """UPDATE signed_prekeys
                       SET public = ?, signature = ?, record = ?, timestamp = ?
                       WHERE prekey_id = ?"""
            self._con.execute(
                query, (public, signature, record, timestamp, signed_pre_key_id)
            )
        self._con.commit()

    def get_current_signed_pre_key_id(self) -> int:
        query = "SELECT MAX(prekey_id) FROM signed_prekeys"
        result = self._con.execute(query).fetchone()
        if result is None or result.max_prekey_id is None:
            return 0
        return result.max_prekey_id

    def get_signed_pre_key_timestamp(self, signed_pre_key_id: int) -> int:
        query = """SELECT timestamp FROM signed_prekeys WHERE prekey_id = ?"""
        result = self._con.execute(query, (signed_pre_key_id,)).fetchone()
        if result is None:
            raise KeyError(f"No such signedprekeyrecord! {signed_pre_key_id}")
        return int(result.timestamp)

    def remove_old_signed_pre_keys(self, older_than: int) -> list[int]:
        current_id = self.get_current_signed_pre_key_id()
        query = """DELETE FROM signed_prekeys
                   WHERE prekey_id != ? AND timestamp < ?
                   RETURNING prekey_id"""
        removed = self._con.execute(query, (current_id, older_than)).fetchall()
        self._con.commit()
        return [row.prekey_id for row in removed]

    def load_signed_pre_key_records(self) -> list[bytes]:
        query = "SELECT record FROM signed_prekeys"
        return [row.record for row in self._con.execute(query).fetchall()]

    # --- KEM prekeys ---

    def get_kem_pre_key_count(self) -> int:
        query = "SELECT COUNT(id) FROM kem_prekeys WHERE last_resort = 0"
        return self._con.execute(query).fetchone().count_id

    def load_pending_kem_pre_keys(self) -> list[tuple[int, bytes, bytes, bytes]]:
        query = """SELECT id, public, signature, record FROM kem_prekeys
                   WHERE last_resort = 0"""
        results = self._con.execute(query).fetchall()
        return [(row.id, row.public, row.signature, row.record) for row in results]

    def allocate_kem_pre_key_ids(self, count: int) -> int:
        return self._allocate_ids("kem", count)

    def store_kem_pre_key(
        self,
        kem_id: int,
        public: bytes,
        signature: bytes,
        record: bytes,
        *,
        last_resort: bool,
    ) -> None:
        query = """INSERT INTO kem_prekeys
                   (id, public, signature, record, last_resort, created)
                   VALUES(?, ?, ?, ?, ?, ?)"""
        self._con.execute(
            query,
            (kem_id, public, signature, record, int(last_resort), int(time.time())),
        )
        self._con.commit()

    def load_kem_signed_pre_key(self) -> tuple[int, bytes, bytes, bytes]:
        query = """SELECT id, public, signature, record FROM kem_prekeys
                   WHERE last_resort = 1 ORDER BY id DESC LIMIT 1"""
        result = self._con.execute(query).fetchone()
        if result is None:
            raise KeyError("No last-resort KEM prekey")
        return result.id, result.public, result.signature, result.record

    def load_last_resort_kem_records(self) -> list[bytes]:
        query = "SELECT record FROM kem_prekeys WHERE last_resort = 1"
        return [row.record for row in self._con.execute(query).fetchall()]

    def is_last_resort_kem_pre_key(self, kem_id: int) -> bool:
        query = "SELECT last_resort FROM kem_prekeys WHERE id = ?"
        row = self._con.execute(query, (kem_id,)).fetchone()
        return row is not None and bool(row.last_resort)

    def remove_old_last_resort_kem_keys(self, older_than: int) -> list[int]:
        current_id = self.load_kem_signed_pre_key()[0]
        query = """DELETE FROM kem_prekeys
                   WHERE last_resort = 1 AND id != ? AND created < ?
                   RETURNING id"""
        removed = self._con.execute(query, (current_id, older_than)).fetchall()
        self._con.commit()
        return [row.id for row in removed]

    def remove_kem_pre_key(self, kem_id: int) -> None:
        query = "DELETE FROM kem_prekeys WHERE id = ?"
        self._con.execute(query, (kem_id,))
        self._con.commit()

    def purge_non_mlkem1024_keys(self) -> int:
        query = "SELECT id, public FROM kem_prekeys"
        rows = self._con.execute(query).fetchall()
        removed = 0
        for row in rows:
            if not row.public or row.public[:1] != bytes([ML_KEM_1024_TAG]):
                self._con.execute("DELETE FROM kem_prekeys WHERE id = ?", (row.id,))
                removed += 1
        if removed:
            self._con.commit()
        return removed

    # --- last-resort replay ---

    def mark_last_resort_used(self, kem_id: int, spk_id: int, base_key: bytes) -> bool:
        query = """INSERT INTO last_resort_replay (kem_id, spk_id, base_key)
                   VALUES(?, ?, ?)"""
        try:
            self._con.execute(query, (kem_id, spk_id, base_key))
            self._con.commit()
        except sqlite3.IntegrityError:
            return False
        return True

    def load_last_resort_uses(self) -> list[tuple[int, int, bytes]]:
        query = "SELECT kem_id, spk_id, base_key FROM last_resort_replay"
        rows = self._con.execute(query).fetchall()
        return [(row.kem_id, row.spk_id, row.base_key) for row in rows]

    def prune_last_resort_by_missing_keys(self) -> None:
        query = """DELETE FROM last_resort_replay
                   WHERE kem_id NOT IN (SELECT id FROM kem_prekeys)"""
        self._con.execute(query)
        self._con.commit()

    # --- sessions ---

    def load_session(self, recipient_id: str, device_id: int) -> bytes | None:
        query = """SELECT record FROM sessions
                   WHERE recipient_id = ? AND device_id = ?"""
        result = self._con.execute(query, (recipient_id, device_id)).fetchone()
        return result.record if result is not None else None

    def store_session(self, recipient_id: str, device_id: int, record: bytes) -> None:
        query = """INSERT INTO sessions(recipient_id, device_id, record, active)
                   VALUES(?, ?, ?, 1)"""
        try:
            self._con.execute(query, (recipient_id, device_id, record))
        except sqlite3.IntegrityError:
            query = """UPDATE sessions SET record = ?, active = 1
                       WHERE recipient_id = ? AND device_id = ?"""
            self._con.execute(query, (record, recipient_id, device_id))

        # Bind this session's remote IK to the device id (classic join key)
        identity_key = session_remote_identity(record)
        if identity_key is not None:
            bind = """UPDATE identities SET device_id = ?
                      WHERE recipient_id = ? AND public_key = ?"""
            self._con.execute(bind, (device_id, recipient_id, bytes(identity_key)))
        self._con.commit()

    def contains_session(self, recipient_id: str, device_id: int) -> bool:
        query = """SELECT record FROM sessions
                   WHERE recipient_id = ? AND device_id = ?"""
        result = self._con.execute(query, (recipient_id, device_id)).fetchone()
        return result is not None

    def delete_session(self, recipient_id: str, device_id: int) -> None:
        self._log.info("Delete session for %s %s", recipient_id, device_id)
        query = "DELETE FROM sessions WHERE recipient_id = ? AND device_id = ?"
        self._con.execute(query, (recipient_id, device_id))
        self._con.commit()

    def get_unacknowledged_count(self, recipient_id: str, device_id: int) -> int:
        return 0

    def get_active_device_tuples(self) -> list[tuple[str, int]]:
        query = """SELECT recipient_id, device_id
                   FROM sessions WHERE active = 1"""
        results = self._con.execute(query).fetchall()
        return [(row.recipient_id, row.device_id) for row in results]

    def set_active_state(self, address: str, devicelist: list[int]) -> None:
        if not devicelist:
            query = "UPDATE sessions SET active = 0 WHERE recipient_id = ?"
            self._con.execute(query, (address,))
            query = "UPDATE identities SET active = 0 WHERE recipient_id = ?"
            self._con.execute(query, (address,))
            self._con.commit()
            return

        placeholders = ", ".join(["?"] * len(devicelist))
        params = (address,) + tuple(devicelist)

        query = f"""
        UPDATE sessions SET active = 1
        WHERE recipient_id = ? AND device_id IN ({placeholders})"""
        self._con.execute(query, params)

        query = f"""
        UPDATE sessions SET active = 0
        WHERE recipient_id = ? AND device_id NOT IN ({placeholders})"""
        self._con.execute(query, params)

        query = f"""
        UPDATE identities SET active = 1
        WHERE recipient_id = ? AND device_id IN ({placeholders})"""
        self._con.execute(query, params)

        query = f"""
        UPDATE identities SET active = 0
        WHERE recipient_id = ? AND device_id NOT IN ({placeholders})"""
        self._con.execute(query, params)
        self._con.commit()

    def set_inactive(self, address: str, device_id: int) -> None:
        query = """UPDATE sessions SET active = 0
                   WHERE recipient_id = ? AND device_id = ?"""
        self._con.execute(query, (address, device_id))
        query = """UPDATE identities SET active = 0
                   WHERE recipient_id = ? AND device_id = ?"""
        self._con.execute(query, (address, device_id))
        self._con.commit()
