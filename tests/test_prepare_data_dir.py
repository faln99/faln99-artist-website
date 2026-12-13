from __future__ import annotations

import sqlite3
from contextlib import closing
import tempfile
import unittest
from pathlib import Path

from prepare_data_dir import copy_sqlite_consistent


class PrepareDataDirectoryTests(unittest.TestCase):
    def test_sqlite_backup_copies_committed_wal_rows(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "source.sqlite3"
            destination = root / "destination.sqlite3"

            connection = sqlite3.connect(source)
            try:
                connection.execute("PRAGMA journal_mode=WAL")
                connection.execute("CREATE TABLE plays (id INTEGER PRIMARY KEY, title TEXT)")
                connection.execute("INSERT INTO plays(title) VALUES ('FALN99 test')")
                connection.commit()
                copy_sqlite_consistent(source, destination)
                # Source connection intentionally remains open; backup API must
                # still include the transaction committed in its WAL.
                with closing(sqlite3.connect(destination)) as copied:
                    row = copied.execute("SELECT title FROM plays").fetchone()
                    self.assertEqual(row[0], "FALN99 test")
            finally:
                connection.close()

    def test_existing_destination_is_atomically_replaced_by_backup(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "source.sqlite3"
            destination = root / "destination.sqlite3"
            with closing(sqlite3.connect(source)) as conn:
                conn.execute("CREATE TABLE value_table (value TEXT)")
                conn.execute("INSERT INTO value_table VALUES ('new')")
                conn.commit()
            with closing(sqlite3.connect(destination)) as conn:
                conn.execute("CREATE TABLE value_table (value TEXT)")
                conn.execute("INSERT INTO value_table VALUES ('old')")
                conn.commit()

            copy_sqlite_consistent(source, destination)
            with closing(sqlite3.connect(destination)) as conn:
                self.assertEqual(conn.execute("SELECT value FROM value_table").fetchone()[0], "new")


if __name__ == "__main__":
    unittest.main()
