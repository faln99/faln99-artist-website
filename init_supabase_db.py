from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv
from postgres_store import PostgresStore

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")


def main() -> int:
    dsn = os.environ.get("SUPABASE_DB_URL", "").strip()
    if not dsn:
        print("ERROR: SUPABASE_DB_URL belum diisi pada file .env.")
        return 2
    store = None
    try:
        store = PostgresStore(dsn)
        store.ensure_schema()
        if not store.healthcheck():
            raise RuntimeError("Health check PostgreSQL tidak berhasil.")
        print("LULUS — koneksi PostgreSQL aktif.")
        print("LULUS — tabel faln99_documents dan faln99_analytics_daily siap.")
        print("LULUS — Row Level Security aktif; tidak ada policy akses publik yang dibuat.")
        print("Database FALN99 siap untuk migrasi metadata.")
        return 0
    except Exception as exc:
        print(f"GAGAL — {exc}")
        return 1
    finally:
        if store:
            store.close()


if __name__ == "__main__":
    raise SystemExit(main())
