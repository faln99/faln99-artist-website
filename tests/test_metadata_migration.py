from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
import zipfile
from unittest import mock
from contextlib import redirect_stdout
import io
import os
import sys
from pathlib import Path

import migrate_to_supabase as migration


class MetadataMigrationTests(unittest.TestCase):
    def make_source(self, root: Path) -> Path:
        root.mkdir(parents=True, exist_ok=True)
        (root / "site.json").write_text(json.dumps({"artist_name": "FALN99"}), encoding="utf-8")
        (root / "library.json").write_text(json.dumps({
            "tracks": {"one.mp3": {"title": "One"}, "two.mp3": {"title": "Two"}},
            "releases": [{"id": "ep-1", "title": "EP 1"}],
            "collections": [{"id": "fear", "title": "Fear"}],
        }), encoding="utf-8")
        (root / ".admin_credentials.json").write_text(json.dumps({"username": "owner", "password_hash": "hash"}), encoding="utf-8")
        (root / ".secret_key").write_text("local-secret-for-backup", encoding="utf-8")
        (root / ".env").write_text("SUPABASE_DB_URL=do-not-back-up\n", encoding="utf-8")
        db = sqlite3.connect(root / "analytics.sqlite3")
        db.execute("CREATE TABLE analytics_daily (day TEXT, event_type TEXT, item_id TEXT, label TEXT, count INTEGER)")
        db.execute("INSERT INTO analytics_daily VALUES (?, ?, ?, ?, ?)", ("2026-12-13", "qualified_play", "one", "", 7))
        db.commit()
        db.close()
        return root

    def test_library_summary_structured_and_legacy(self):
        structured = {"tracks": {"a": {}, "b": {}}, "releases": [{}], "collections": [{}, {}]}
        self.assertEqual(migration.library_summary(structured), {"tracks": 2, "releases": 1, "collections": 2})
        legacy = {"a.mp3": {}, "b.mp3": {}}
        self.assertEqual(migration.library_summary(legacy), {"tracks": 2, "releases": 0, "collections": 0})

    def test_validation_requires_site_and_library(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "site.json").write_text("{}", encoding="utf-8")
            with self.assertRaises(ValueError):
                migration.validate_documents(root)

    def test_private_backup_contains_state_but_not_env_and_valid_sqlite_snapshot(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "old-install"
            self.make_source(root)
            backup = migration.create_private_backup(root, Path(temp) / "backups")
            self.assertTrue(backup.is_file())
            with zipfile.ZipFile(backup) as archive:
                names = set(archive.namelist())
                self.assertIn("site.json", names)
                self.assertIn("library.json", names)
                self.assertIn(".admin_credentials.json", names)
                self.assertIn(".secret_key", names)
                self.assertIn("analytics.sqlite3", names)
                self.assertIn("backup_manifest.json", names)
                self.assertNotIn(".env", names)
                manifest = json.loads(archive.read("backup_manifest.json"))
                self.assertTrue(any(item["name"] == ".secret_key" for item in manifest["included_files"]))
                sqlite_bytes = archive.read("analytics.sqlite3")
            temp_db = Path(temp) / "restored.sqlite3"
            temp_db.write_bytes(sqlite_bytes)
            with sqlite3.connect(temp_db) as conn:
                row = conn.execute("SELECT count FROM analytics_daily").fetchone()
            self.assertEqual(row, (7,))


    def test_cli_migration_creates_backup_and_verifies_cloud_data(self):
        class FakeStore:
            instances = []

            def __init__(self, _dsn):
                self.documents = {}
                self.analytics = {}
                self.__class__.instances.append(self)

            def ensure_schema(self):
                return None

            def healthcheck(self):
                return True

            def get_document(self, key):
                return self.documents.get(key)

            def set_document(self, key, payload, *, overwrite=True):
                if key in self.documents and not overwrite:
                    return False
                self.documents[key] = payload
                return True

            def read_analytics(self, start_day):
                return [
                    {"day": key[0], "event_type": key[1], "item_id": key[2], "label": key[3], "count": value}
                    for key, value in sorted(self.analytics.items()) if key[0] >= start_day
                ]

            def migrate_analytics_rows(self, rows, *, overwrite=False):
                inserted = 0
                for day, event, item, label, count in rows:
                    key = (day, event, item, label)
                    if key not in self.analytics or overwrite:
                        self.analytics[key] = count
                        inserted += 1
                return inserted

            def close(self):
                return None

        with tempfile.TemporaryDirectory() as temp:
            root = self.make_source(Path(temp) / "old-install")
            backup_dir = Path(temp) / "backup-output"
            argv = ["migrate_to_supabase.py", "--source", str(root), "--backup-dir", str(backup_dir)]
            output = io.StringIO()
            with mock.patch.object(migration, "PostgresStore", FakeStore), \
                 mock.patch.dict(os.environ, {"SUPABASE_DB_URL": "postgresql://fake"}), \
                 mock.patch.object(sys, "argv", argv), \
                 mock.patch("builtins.input", return_value="MIGRATE FALN99"), \
                 redirect_stdout(output):
                result = migration.main()

            self.assertEqual(result, 0, output.getvalue())
            store = FakeStore.instances[-1]
            self.assertIn("site", store.documents)
            self.assertIn("library", store.documents)
            self.assertIn("admin_credentials", store.documents)
            self.assertEqual(list(store.analytics.values()), [7])
            backups = list(backup_dir.glob("*.zip"))
            self.assertEqual(len(backups), 1)
            self.assertIn("HASIL: MIGRASI METADATA SELESAI DAN TERVERIFIKASI.", output.getvalue())

    def test_backup_errors_when_no_source_state_exists(self):
        with tempfile.TemporaryDirectory() as temp:
            with self.assertRaises(ValueError):
                migration.create_private_backup(Path(temp), Path(temp) / "backups")


if __name__ == "__main__":
    unittest.main()
