from __future__ import annotations

import contextlib
import json
import unittest

from postgres_store import PostgresStore


class FakeResult:
    def __init__(self, row=None, rowcount=0, rows=None):
        self._row = row
        self.rowcount = rowcount
        self._rows = rows or []

    def fetchone(self):
        return self._row

    def fetchall(self):
        return self._rows


class FakeConnection:
    def __init__(self, pool):
        self.pool = pool
        self.rowcount = 0

    def execute(self, sql, params=None):
        params = params or ()
        normalized = " ".join(sql.split()).lower()
        self.pool.statements.append(normalized)
        if normalized.startswith("select 1"):
            return FakeResult((1,))
        if "select payload from public.faln99_documents" in normalized:
            value = self.pool.documents.get(params[0])
            return FakeResult((value,) if value is not None else None)
        if normalized.startswith("insert into public.faln99_documents"):
            key, payload = params
            if "do nothing" in normalized and key in self.pool.documents:
                return FakeResult(None, 0)
            self.pool.documents[key] = json.loads(payload)
            return FakeResult((key,), 1)
        if normalized.startswith("insert into public.faln99_analytics_daily"):
            key = tuple(params[:4])
            if len(params) == 5:
                if "do nothing" in normalized and key in self.pool.analytics:
                    self.rowcount = 0
                    return FakeResult(rowcount=0)
                self.pool.analytics[key] = int(params[4])
            else:
                self.pool.analytics[key] = self.pool.analytics.get(key, 0) + 1
            self.rowcount = 1
            return FakeResult(rowcount=1)
        if normalized.startswith("select day, event_type, item_id, label, count"):
            start = params[0]
            rows = [
                (d, event, item, label, count)
                for (d, event, item, label), count in sorted(self.pool.analytics.items())
                if d >= start
            ]
            return FakeResult(rows=rows)
        if normalized.startswith("delete from public.faln99_analytics_daily"):
            cutoff = params[0]
            self.pool.analytics = {key: value for key, value in self.pool.analytics.items() if key[0] >= cutoff}
            return FakeResult(rowcount=1)
        self.rowcount = 1
        return FakeResult(rowcount=1)

    def cursor(self):
        return contextlib.nullcontext(self)

    def executemany(self, sql, rows):
        for row in rows:
            self.execute(sql, row)


class FakePool:
    def __init__(self):
        self.documents = {}
        self.analytics = {}
        self.statements = []

    @contextlib.contextmanager
    def connection(self):
        yield FakeConnection(self)


class PostgresStoreTests(unittest.TestCase):
    def setUp(self):
        self.pool = FakePool()
        self.store = PostgresStore("postgresql://test", pool=self.pool)

    def test_schema_is_created_and_rls_enabled(self):
        self.store.ensure_schema()
        self.assertTrue(any("enable row level security" in sql for sql in self.pool.statements))
        self.assertTrue(any("revoke all" in sql for sql in self.pool.statements))

    def test_documents_insert_read_and_no_overwrite(self):
        self.assertTrue(self.store.set_document("library", {"tracks": {}}))
        self.assertEqual(self.store.get_document("library"), {"tracks": {}})
        self.assertFalse(self.store.set_document("library", {"tracks": {"x": {}}}, overwrite=False))
        self.assertEqual(self.store.get_document("library"), {"tracks": {}})
        self.assertTrue(self.store.set_document("library", {"tracks": {"x": {}}}))

    def test_analytics_batch_and_read(self):
        batch = [
            ("2026-12-13", "qualified_play", "track-a", ""),
            ("2026-12-13", "qualified_play", "track-a", ""),
            ("2026-12-13", "mood_explore", "fear", "Fear"),
        ]
        self.store.persist_analytics_batch(batch, "2024-12-13")
        rows = self.store.read_analytics("2026-12-01")
        by_type = {row["event_type"]: row["count"] for row in rows}
        self.assertEqual(by_type["qualified_play"], 2)
        self.assertEqual(by_type["mood_explore"], 1)

    def test_analytics_migration_is_idempotent(self):
        rows = [("2026-12-13", "qualified_play", "track-a", "", 5)]
        self.assertEqual(self.store.migrate_analytics_rows(rows), 1)
        self.assertEqual(self.store.migrate_analytics_rows(rows), 0)
        self.assertEqual(self.store.read_analytics("2026-12-13")[0]["count"], 5)
        self.assertEqual(self.store.migrate_analytics_rows(rows, overwrite=True), 1)


if __name__ == "__main__":
    unittest.main()
