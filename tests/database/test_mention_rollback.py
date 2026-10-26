# SPDX-FileCopyrightText: Contributors to Gajim <https://gajim.org/>
#
# SPDX-License-Identifier: GPL-3.0-only

import importlib.util
import json
import sqlite3
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

import sqlalchemy as sa

from gajim.common.storage.archive import migration
from gajim.common.storage.archive import models as mod

SCRIPT = Path(__file__).resolve().parents[2] / "scripts/rollback_explicit_mentions.py"
SPEC = importlib.util.spec_from_file_location("mention_rollback", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
rollback = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = rollback
SPEC.loader.exec_module(rollback)


class MentionsRollbackTest(unittest.TestCase):
    def setUp(self) -> None:
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        self.path = self.directory / "logs.db"
        self.backup = self.directory / "before.db"
        # Use the actual archive model, including all unrelated tables/indices.
        engine = sa.create_engine(sa.URL.create("sqlite", database=str(self.path)))
        mod.Base.metadata.create_all(engine)
        engine.dispose()
        self.draft = {
            "text": "A draft with \u03b1 and a reply",
            "reply_pk": 1,
            "mentions": [{"occupant_id": "alice", "begin": 0, "end": 1}],
        }
        with sqlite3.connect(self.path) as connection:
            connection.executescript("""
                PRAGMA user_version = 21;
                INSERT INTO account(pk, jid) VALUES(1, 'alice@example.test');
                INSERT INTO remote(pk, jid) VALUES(1, 'room@example.test');
                INSERT INTO message(pk, fk_account_pk, fk_remote_pk, type,
                                    direction, timestamp, state, id, text, mention_count)
                    VALUES(1, 1, 1, 3, 1, 42, 1, 'original', 'Hello Alice', 1);
                INSERT INTO message(pk, fk_account_pk, fk_remote_pk, type,
                                    direction, timestamp, state, id, text, correction_id)
                    VALUES(2, 1, 1, 3, 1, 43, 1, 'correction', 'Hello again', 'original');
                INSERT INTO mention(fk_message_pk, occupant_id, active, noping, unknown_modifiers)
                    VALUES(1, 'alice', 0, 1, '[]');
            """)
            connection.execute(
                "INSERT INTO contact(pk, fk_account_pk, fk_remote_pk, timestamp, draft) VALUES(1, 1, 1, 42, ?)",
                (json.dumps(self.draft),),
            )

    def dump(self, path: Path | None = None) -> list[str]:
        with sqlite3.connect(path or self.path) as connection:
            return list(connection.iterdump())

    def apply(self):
        return rollback.rollback_archive(
            self.path, apply=True, gajim_stopped=True, backup=self.backup
        )

    def test_default_is_read_only_and_needs_no_gajim_imports(self):
        original = self.path.read_bytes()
        result = subprocess.run(  # noqa: S603
            [sys.executable, "-I", str(SCRIPT), str(self.path)],
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertIn("Dry run", result.stdout)
        self.assertIn("Messages preserved: 2", result.stdout)
        self.assertEqual(self.path.read_bytes(), original)
        self.assertFalse(self.backup.exists())

    def test_apply_preserves_legacy_data_schema_and_private_backup(self):
        original = self.dump()
        with sqlite3.connect(self.path) as connection:
            columns = [
                row[1]
                for row in connection.execute("PRAGMA table_info(message)")
                if row[1] != "mention_count"
            ]
            query = (
                "SELECT "
                + ", ".join(f'"{column}"' for column in columns)
                + " FROM message ORDER BY pk"
            )
            messages = connection.execute(query).fetchall()
            schema = connection.execute(
                "SELECT type, name, sql FROM sqlite_schema WHERE tbl_name NOT IN ('message', 'mention') ORDER BY name"
            ).fetchall()
        inspection, backup = self.apply()
        self.assertEqual(inspection.messages, 2)
        self.assertEqual(inspection.mentions, 1)
        self.assertEqual(backup, self.backup)
        self.assertEqual(self.dump(self.backup), original)
        if sys.platform != "win32":
            self.assertEqual(self.backup.stat().st_mode & 0o777, 0o600)
        with sqlite3.connect(self.path) as connection:
            self.assertEqual(
                connection.execute("PRAGMA user_version").fetchone()[0], 20
            )
            self.assertEqual(connection.execute(query).fetchall(), messages)
            self.assertEqual(
                connection.execute(
                    "SELECT type, name, sql FROM sqlite_schema WHERE tbl_name NOT IN ('message', 'mention') ORDER BY name"
                ).fetchall(),
                schema,
            )
            self.assertNotIn("mention_count", rollback._columns(connection, "message"))
            self.assertFalse(rollback._columns(connection, "mention"))
            self.assertEqual(
                json.loads(
                    connection.execute("SELECT draft FROM contact").fetchone()[0]
                ),
                {"text": self.draft["text"], "reply_pk": 1},
            )
            self.assertEqual(
                connection.execute("PRAGMA foreign_key_check").fetchall(), []
            )

    def test_wal_backup_includes_committed_uncheckpointed_messages(self):
        with sqlite3.connect(self.path) as live:
            live.execute("PRAGMA journal_mode=WAL")
            live.execute("PRAGMA wal_autocheckpoint=0")
            live.execute("UPDATE message SET text='Committed in WAL' WHERE pk=1")
            live.commit()
            self.assertTrue(Path(str(self.path) + "-wal").stat().st_size)
            self.apply()
            with sqlite3.connect(self.backup) as backup:
                self.assertEqual(
                    backup.execute("SELECT text FROM message WHERE pk=1").fetchone()[0],
                    "Committed in WAL",
                )
                self.assertEqual(
                    backup.execute("PRAGMA user_version").fetchone()[0], 21
                )

    def test_actual_forward_migration_works_again(self):
        self.apply()
        engine = sa.create_engine(sa.URL.create("sqlite", database=str(self.path)))

        def set_version(version: int) -> None:
            with engine.begin() as connection:
                connection.exec_driver_sql(f"PRAGMA user_version = {version}")

        try:
            migration.run(
                SimpleNamespace(
                    get_engine=lambda: engine, set_user_version=set_version
                ),
                20,
            )
        finally:
            engine.dispose()
        with sqlite3.connect(self.path) as connection:
            self.assertEqual(
                connection.execute("PRAGMA user_version").fetchone()[0], 21
            )
            self.assertEqual(
                connection.execute("SELECT COUNT(*) FROM mention").fetchone()[0], 0
            )
            self.assertEqual(
                connection.execute("SELECT COUNT(*) FROM message").fetchone()[0], 2
            )

    def test_confirmation_required_and_missing_file_not_created(self):
        with self.assertRaises(rollback.RollbackError):
            rollback.rollback_archive(self.path, apply=True)
        missing = self.directory / "missing.db"
        with self.assertRaises(FileNotFoundError):
            rollback.rollback_archive(missing)
        self.assertFalse(missing.exists())
        self.assertFalse(self.backup.exists())

    def test_unknown_versions_rejected_including_already_rolled_back(self):
        for version in (0, 20, 22):
            with self.subTest(version=version):
                with sqlite3.connect(self.path) as connection:
                    connection.execute(f"PRAGMA user_version={version}")
                before = self.dump()
                with self.assertRaises(rollback.RollbackError):
                    self.apply()
                self.assertEqual(self.dump(), before)
                self.assertFalse(self.backup.exists())

    def test_does_not_overwrite_backup(self):
        self.backup.write_text("keep me")
        before = self.dump()
        with self.assertRaises(FileExistsError):
            self.apply()
        self.assertEqual(self.backup.read_text(), "keep me")
        self.assertEqual(self.dump(), before)

    def test_busy_writer_fails_without_changes_or_backup(self):
        before = self.dump()
        with sqlite3.connect(self.path) as connection:
            connection.execute("BEGIN IMMEDIATE")
            with self.assertRaises(sqlite3.OperationalError):
                self.apply()
        self.assertFalse(self.backup.exists())
        self.assertEqual(self.dump(), before)

    def test_unknown_schema_extensions_are_not_dropped(self):
        statements = [
            "ALTER TABLE mention ADD COLUMN future TEXT",
            "CREATE INDEX extra_mention_index ON mention(jid)",
            "CREATE VIEW mention_view AS SELECT mention_count FROM message",
            "CREATE TABLE extension(ref INTEGER REFERENCES mention(pk))",
        ]
        for statement in statements:
            with self.subTest(statement=statement):
                copy = self.directory / "extension.db"
                with (
                    sqlite3.connect(self.path) as source,
                    sqlite3.connect(copy) as target,
                ):
                    source.backup(target)
                    target.execute(statement)
                before = self.dump(copy)
                with self.assertRaises(rollback.RollbackError):
                    rollback.rollback_archive(copy, apply=True, gajim_stopped=True)
                self.assertEqual(self.dump(copy), before)
                copy.unlink()

    def test_invalid_draft_refuses_before_backup(self):
        for draft in (
            "not JSON",
            "null",
            "[]",
            "1",
            '"draft"',
            '{"text":"draft", "reply_pk":null, "future":true}',
        ):
            with self.subTest(draft=draft):
                with sqlite3.connect(self.path) as connection:
                    connection.execute("UPDATE contact SET draft=?", (draft,))
                before = self.dump()
                with self.assertRaises(rollback.RollbackError):
                    self.apply()
                self.assertEqual(self.dump(), before)
                self.assertFalse(self.backup.exists())

    def test_error_after_ddl_rolls_back_entire_change_and_keeps_backup(self):
        before = self.dump()
        with (
            patch.object(
                rollback,
                "_check_integrity",
                side_effect=[None, None, rollback.RollbackError("injected failure")],
            ),
            self.assertRaisesRegex(rollback.RollbackError, "archive unchanged"),
        ):
            self.apply()
        self.assertEqual(self.dump(), before)
        self.assertEqual(self.dump(self.backup), before)
        with sqlite3.connect(self.path) as connection:
            self.assertEqual(
                connection.execute("PRAGMA user_version").fetchone()[0], 21
            )

    def test_backup_error_does_not_change_source(self):
        before = self.dump()
        with (
            patch.object(
                rollback,
                "_check_integrity",
                side_effect=[None, rollback.RollbackError("bad backup")],
            ),
            self.assertRaises(rollback.RollbackError),
        ):
            self.apply()
        self.assertEqual(self.dump(), before)
        self.assertFalse(self.backup.exists())


if __name__ == "__main__":
    unittest.main()
