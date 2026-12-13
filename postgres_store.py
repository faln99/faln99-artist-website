"""PostgreSQL persistence adapter for FALN99 (Supabase PostgreSQL compatible).

Only server-side code should use this adapter. Never expose SUPABASE_DB_URL to a browser.
"""
from __future__ import annotations

import json
import threading
from typing import Any


class PostgresStoreError(RuntimeError):
    """Raised when the persistent PostgreSQL store cannot be used."""


class PostgresStore:
    def __init__(
        self,
        dsn: str,
        *,
        min_size: int = 1,
        max_size: int = 5,
        pool: Any | None = None,
    ) -> None:
        if not dsn or not dsn.strip():
            raise PostgresStoreError("SUPABASE_DB_URL belum diatur.")
        self._schema_lock = threading.Lock()
        self._schema_ready = False
        if pool is not None:
            self.pool = pool
            self._owns_pool = False
            return
        try:
            from psycopg_pool import ConnectionPool

            connection_uri = dsn.strip()
            if "sslmode=" not in connection_uri:
                connection_uri += "&sslmode=require" if "?" in connection_uri else "?sslmode=require"
            self.pool = ConnectionPool(
                conninfo=connection_uri,
                min_size=min_size,
                max_size=max_size,
                timeout=10,
                kwargs={"autocommit": True, "connect_timeout": 8, "application_name": "faln99-web"},
                open=True,
            )
            self._owns_pool = True
        except Exception as exc:  # pragma: no cover - depends on deployed driver/network
            raise PostgresStoreError(f"Tidak dapat membuka pool PostgreSQL: {exc}") from exc

    def close(self) -> None:
        if self._owns_pool:
            self.pool.close()

    def ensure_schema(self) -> None:
        if self._schema_ready:
            return
        with self._schema_lock:
            if self._schema_ready:
                return
            statements = (
                """
                CREATE TABLE IF NOT EXISTS public.faln99_documents (
                    document_key TEXT PRIMARY KEY,
                    payload JSONB NOT NULL,
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                )
                """,
                """
                CREATE TABLE IF NOT EXISTS public.faln99_analytics_daily (
                    day TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    item_id TEXT NOT NULL DEFAULT '',
                    label TEXT NOT NULL DEFAULT '',
                    count BIGINT NOT NULL DEFAULT 0 CHECK (count >= 0),
                    PRIMARY KEY (day, event_type, item_id, label)
                )
                """,
                "CREATE INDEX IF NOT EXISTS idx_faln99_analytics_day ON public.faln99_analytics_daily(day)",
                "ALTER TABLE public.faln99_documents ENABLE ROW LEVEL SECURITY",
                "ALTER TABLE public.faln99_analytics_daily ENABLE ROW LEVEL SECURITY",
                "REVOKE ALL ON TABLE public.faln99_documents FROM PUBLIC, anon, authenticated",
                "REVOKE ALL ON TABLE public.faln99_analytics_daily FROM PUBLIC, anon, authenticated",
            )
            try:
                with self.pool.connection() as conn:
                    for statement in statements:
                        conn.execute(statement)
            except Exception as exc:
                raise PostgresStoreError(f"Gagal menyiapkan skema PostgreSQL FALN99: {exc}") from exc
            self._schema_ready = True

    def healthcheck(self) -> bool:
        try:
            with self.pool.connection() as conn:
                row = conn.execute("SELECT 1").fetchone()
            return bool(row and row[0] == 1)
        except Exception as exc:
            raise PostgresStoreError(f"Koneksi PostgreSQL tidak tersedia: {exc}") from exc

    def get_document(self, key: str) -> Any | None:
        self.ensure_schema()
        try:
            with self.pool.connection() as conn:
                row = conn.execute(
                    "SELECT payload FROM public.faln99_documents WHERE document_key = %s",
                    (key,),
                ).fetchone()
            if not row:
                return None
            payload = row[0]
            return json.loads(payload) if isinstance(payload, str) else payload
        except Exception as exc:
            raise PostgresStoreError(f"Gagal membaca dokumen '{key}' dari PostgreSQL: {exc}") from exc

    def set_document(self, key: str, payload: Any, *, overwrite: bool = True) -> bool:
        self.ensure_schema()
        encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        try:
            with self.pool.connection() as conn:
                if overwrite:
                    conn.execute(
                        """
                        INSERT INTO public.faln99_documents(document_key, payload, updated_at)
                        VALUES (%s, %s::jsonb, NOW())
                        ON CONFLICT (document_key) DO UPDATE
                        SET payload = EXCLUDED.payload, updated_at = NOW()
                        """,
                        (key, encoded),
                    )
                    return True
                cursor = conn.execute(
                    """
                    INSERT INTO public.faln99_documents(document_key, payload, updated_at)
                    VALUES (%s, %s::jsonb, NOW())
                    ON CONFLICT (document_key) DO NOTHING
                    RETURNING document_key
                    """,
                    (key, encoded),
                )
                return cursor.fetchone() is not None
        except Exception as exc:
            raise PostgresStoreError(f"Gagal menyimpan dokumen '{key}' ke PostgreSQL: {exc}") from exc

    def persist_analytics_batch(self, batch: list[tuple[str, str, str, str]], cutoff_day: str | None = None) -> None:
        if not batch:
            return
        self.ensure_schema()
        try:
            with self.pool.connection() as conn:
                with conn.cursor() as cursor:
                    cursor.executemany(
                        """
                        INSERT INTO public.faln99_analytics_daily(day, event_type, item_id, label, count)
                        VALUES (%s, %s, %s, %s, 1)
                        ON CONFLICT (day, event_type, item_id, label)
                        DO UPDATE SET count = public.faln99_analytics_daily.count + 1
                        """,
                        batch,
                    )
                    if cutoff_day:
                        cursor.execute(
                            "DELETE FROM public.faln99_analytics_daily WHERE day < %s",
                            (cutoff_day,),
                        )
        except Exception as exc:
            raise PostgresStoreError(f"Gagal menyimpan batch analitik ke PostgreSQL: {exc}") from exc

    def read_analytics(self, start_day: str) -> list[dict[str, Any]]:
        self.ensure_schema()
        try:
            with self.pool.connection() as conn:
                rows = conn.execute(
                    """
                    SELECT day, event_type, item_id, label, count
                    FROM public.faln99_analytics_daily
                    WHERE day >= %s
                    ORDER BY day
                    """,
                    (start_day,),
                ).fetchall()
            return [
                {
                    "day": row[0], "event_type": row[1], "item_id": row[2],
                    "label": row[3], "count": int(row[4]),
                }
                for row in rows
            ]
        except Exception as exc:
            raise PostgresStoreError(f"Gagal membaca analitik dari PostgreSQL: {exc}") from exc

    def migrate_analytics_rows(self, rows: list[tuple[str, str, str, str, int]], *, overwrite: bool = False) -> int:
        """Idempotently import SQLite aggregates; existing day/key aggregates are kept."""
        if not rows:
            return 0
        self.ensure_schema()
        try:
            inserted = 0
            with self.pool.connection() as conn:
                with conn.cursor() as cursor:
                    for row in rows:
                        conflict_clause = (
                            "DO UPDATE SET count = EXCLUDED.count"
                            if overwrite else "DO NOTHING"
                        )
                        cursor.execute(
                            f"""
                            INSERT INTO public.faln99_analytics_daily(day, event_type, item_id, label, count)
                            VALUES (%s, %s, %s, %s, %s)
                            ON CONFLICT (day, event_type, item_id, label) {conflict_clause}
                            """,
                            row,
                        )
                        if cursor.rowcount == 1:
                            inserted += 1
            # A subsequent migration run intentionally does not double-count rows.
            return inserted
        except Exception as exc:
            raise PostgresStoreError(f"Gagal memigrasikan analitik ke PostgreSQL: {exc}") from exc
