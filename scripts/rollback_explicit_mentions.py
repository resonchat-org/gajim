#!/usr/bin/env python3

# SPDX-FileCopyrightText: Contributors to Gajim <https://gajim.org/>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Offline recovery from the experimental XEP-0513 archive schema 21 to 20.

Uses only the Python standard library; does not import or launch Gajim.
Defaults to a read-only inspection. See docs/explicit-mentions.md.
"""

from typing import cast

import argparse
import json
import os
import re
import sqlite3
import sys
import uuid
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

SOURCE_VERSION = 21
TARGET_VERSION = 20
MENTION_COLUMNS = {
    "pk": "INTEGER",
    "fk_message_pk": "INTEGER",
    "jid": "TEXT",
    "occupant_id": "TEXT",
    "group": "TEXT",
    "uri": "TEXT",
    "begin": "INTEGER",
    "end": "INTEGER",
    "language": "TEXT",
    "active": "BOOLEAN",
    "noping": "BOOLEAN",
    "unknown_modifiers": "JSON",
}


class RollbackError(Exception):
    pass


@dataclass(frozen=True)
class Inspection:
    messages: int
    mentions: int
    annotated_messages: int
    draft_updates: tuple[tuple[str, int], ...]


def _connect(path: Path, mode: str) -> sqlite3.Connection:
    connection = sqlite3.connect(
        f"{path.as_uri()}?mode={mode}", uri=True, timeout=0, isolation_level=None
    )
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute("PRAGMA trusted_schema = OFF")
    return connection


def _columns(
    connection: sqlite3.Connection, table: str
) -> dict[str, tuple[object, ...]]:
    return {
        row[1]: row
        for row in connection.execute("SELECT * FROM pragma_table_xinfo(?)", (table,))
    }


def _check_integrity(connection: sqlite3.Connection) -> None:
    if connection.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
        raise RollbackError("SQLite integrity check failed; no rollback is safe.")
    if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
        raise RollbackError("Foreign key violations exist; repair them separately.")


def inspect_archive(connection: sqlite3.Connection) -> Inspection:
    version = connection.execute("PRAGMA user_version").fetchone()[0]
    if version != SOURCE_VERSION:
        raise RollbackError(f"Expected schema 21, found {version}; refusing to guess.")
    for table, required in {
        "account": {"pk", "jid"},
        "remote": {"pk", "jid"},
        "contact": {"pk", "draft", "fk_account_pk", "fk_remote_pk"},
        "message": {
            "pk",
            "text",
            "id",
            "timestamp",
            "type",
            "direction",
            "fk_account_pk",
            "fk_remote_pk",
            "mention_count",
        },
    }.items():
        if not required <= _columns(connection, table).keys():
            raise RollbackError(f"Unexpected {table!r} schema; not this Gajim archive.")
    column = _columns(connection, "message")["mention_count"]
    if column[2:6] != ("INTEGER", 0, None, 0) or column[6] != 0:
        raise RollbackError("Unexpected message.mention_count column definition.")
    columns = _columns(connection, "mention")
    if {name: row[2] for name, row in columns.items()} != MENTION_COLUMNS:
        raise RollbackError("Unexpected mention table; refusing to drop unknown data.")
    if columns["pk"][5] != 1 or any(row[6] for row in columns.values()):
        raise RollbackError("Unexpected mention primary key or generated columns.")
    keys = connection.execute("PRAGMA foreign_key_list(mention)").fetchall()
    if len(keys) != 1 or keys[0][2:5] != ("message", "fk_message_pk", "pk"):
        raise RollbackError("Unexpected mention foreign keys.")
    index = connection.execute("PRAGMA index_info(idx_mention_message)").fetchall()
    if len(index) != 1 or index[0][2] != "fk_message_pk":
        raise RollbackError("Missing or unexpected mention index.")
    for kind, name, sql in connection.execute(
        "SELECT type, name, sql FROM sqlite_schema "
        "WHERE type IN ('index', 'trigger', 'view') AND sql IS NOT NULL"
    ):
        if name == "idx_mention_message" and kind == "index":
            continue
        if re.search(r"\b(?:mention|mention_count)\b", sql, re.IGNORECASE):
            raise RollbackError(f"Additional {kind} {name!r} depends on mention data.")
    for (table,) in connection.execute(
        "SELECT name FROM sqlite_schema WHERE type = 'table'"
    ):
        for key in connection.execute(
            "SELECT * FROM pragma_foreign_key_list(?)", (table,)
        ):
            if key[2] == "mention":
                raise RollbackError(f"Table {table!r} references mention data.")
    _check_integrity(connection)
    updates: list[tuple[str, int]] = []
    for pk, raw in connection.execute(
        "SELECT pk, draft FROM contact WHERE draft IS NOT NULL"
    ):
        try:
            draft = json.loads(raw)
        except (ValueError, TypeError) as error:
            raise RollbackError(f"Invalid draft JSON at contact {pk}.") from error
        if not isinstance(draft, dict):
            raise RollbackError(f"Unrecognized draft format at contact {pk}.")
        draft = cast(dict[str, object], draft)
        if (
            not {"text", "reply_pk"} <= draft.keys()
            or not draft.keys() <= {"text", "reply_pk", "mentions"}
            or not isinstance(draft["text"], str)
            or (draft["reply_pk"] is not None and type(draft["reply_pk"]) is not int)
            or ("mentions" in draft and not isinstance(draft["mentions"], list))
        ):
            raise RollbackError(f"Unrecognized draft format at contact {pk}.")
        if "mentions" in draft:
            del draft["mentions"]
            updates.append((json.dumps(draft), pk))
    return Inspection(
        messages=connection.execute("SELECT COUNT(*) FROM message").fetchone()[0],
        mentions=connection.execute("SELECT COUNT(*) FROM mention").fetchone()[0],
        annotated_messages=connection.execute(
            "SELECT COUNT(*) FROM message WHERE mention_count IS NOT NULL"
        ).fetchone()[0],
        draft_updates=tuple(updates),
    )


def _backup(database: Path, destination: Path) -> None:
    # Never truncate an existing file or a symlink. Backups contain private chats.
    descriptor = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    os.close(descriptor)
    try:
        # The writer reservation is held by a different connection. Backing up
        # that write connection itself would keep returning SQLITE_BUSY.
        with (
            closing(_connect(database, "ro")) as source,
            closing(sqlite3.connect(destination)) as target,
        ):

            def progress(status: int, _remaining: int, _total: int) -> None:
                if status in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                    raise RollbackError("Database is busy during backup.")

            source.backup(target, pages=256, progress=progress, sleep=0)
            _check_integrity(target)
            if target.execute("PRAGMA user_version").fetchone()[0] != SOURCE_VERSION:
                raise RollbackError("Backup schema does not match the source.")
        with destination.open("rb") as file:
            os.fsync(file.fileno())
    except BaseException:
        destination.unlink(missing_ok=True)
        raise


def _rollback(connection: sqlite3.Connection, inspection: Inspection) -> None:
    connection.executemany(
        "UPDATE contact SET draft = ? WHERE pk = ?", inspection.draft_updates
    )
    connection.execute("DROP TABLE mention")
    connection.execute("ALTER TABLE message DROP COLUMN mention_count")
    connection.execute(f"PRAGMA user_version = {TARGET_VERSION}")
    _check_integrity(connection)
    if (
        connection.execute("SELECT COUNT(*) FROM message").fetchone()[0]
        != inspection.messages
    ):
        raise RollbackError("Message count changed; rolling back the transaction.")


def rollback_archive(
    database: Path,
    *,
    apply: bool = False,
    gajim_stopped: bool = False,
    backup: Path | None = None,
) -> tuple[Inspection, Path | None]:
    if sqlite3.sqlite_version_info < (3, 35, 0):
        raise RollbackError("SQLite 3.35 or newer is required for DROP COLUMN.")
    if apply and not gajim_stopped:
        raise RollbackError(
            "Close Gajim using this archive, then pass --gajim-stopped."
        )
    database = database.expanduser().resolve(strict=True)
    if not database.is_file():
        raise RollbackError("The database path must be an existing regular file.")
    backup_path = None
    with closing(_connect(database, "rw" if apply else "ro")) as connection:
        # Reserve the only writer before inspection/backup. Readers (including
        # the backup connection) still work in both WAL and rollback-journal mode.
        connection.execute("BEGIN IMMEDIATE" if apply else "BEGIN")
        inspection = inspect_archive(connection)
        if not apply:
            return inspection, None
        backup_path = (
            backup.expanduser().absolute()
            if backup
            else database.with_name(
                f"{database.name}.before-xep0513-rollback-{uuid.uuid4().hex}.bak"
            )
        )
        _backup(database, backup_path)
        try:
            _rollback(connection, inspection)
            connection.commit()
        except (sqlite3.Error, RollbackError) as error:
            connection.rollback()
            raise RollbackError(
                f"Rollback aborted; archive unchanged. Backup retained: {backup_path}"
            ) from error
    return inspection, backup_path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "database",
        type=Path,
        help="Explicit path to the archive (logs.db), not settings.sqlite",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Remove mention metadata and downgrade schema 21 to 20",
    )
    parser.add_argument(
        "--gajim-stopped",
        action="store_true",
        help="Confirm Gajim using this archive is fully stopped",
    )
    parser.add_argument(
        "--backup",
        type=Path,
        help="New backup filename; defaults to a unique sibling of the archive",
    )
    args = parser.parse_args(argv)
    try:
        inspection, backup = rollback_archive(
            args.database,
            apply=args.apply,
            gajim_stopped=args.gajim_stopped,
            backup=args.backup,
        )
    except (OSError, sqlite3.Error, RollbackError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 2
    print(f"{'Rolled back' if args.apply else 'Dry run'}: schema 21 -> 20")
    print(f"Messages preserved: {inspection.messages}")
    action = "removed" if args.apply else "to remove"
    print(f"Mention rows {action}: {inspection.mentions}")
    print(f"Message counts {action}: {inspection.annotated_messages}")
    print(f"Drafts losing mention annotations: {len(inspection.draft_updates)}")
    if backup is not None:
        print(f"Backup: {backup}")
    else:
        print("No changes made. Applying requires --apply --gajim-stopped.")
    print("Mention metadata is lost in the downgraded archive, not in the backup.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
