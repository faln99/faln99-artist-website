from __future__ import annotations

import argparse
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
import os
import sqlite3
import tempfile
from pathlib import Path
from typing import Any
import zipfile

from dotenv import load_dotenv
from postgres_store import PostgresStore

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")
DOCUMENTS = {
    "site.json": "site",
    "library.json": "library",
    ".admin_credentials.json": "admin_credentials",
}
BACKUP_FILES = (*DOCUMENTS.keys(), ".secret_key", "analytics.sqlite3")


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def read_analytics(path: Path) -> list[tuple[str, str, str, str, int]]:
    if not path.is_file():
        return []
    with closing(sqlite3.connect(path, timeout=15)) as conn:
        rows = conn.execute(
            "SELECT day, event_type, item_id, label, count FROM analytics_daily ORDER BY day, event_type, item_id, label"
        ).fetchall()
    return [(str(day), str(event), str(item), str(label), int(count)) for day, event, item, label, count in rows]


def copy_sqlite_consistent(source: Path, target: Path) -> None:
    """Create a consistent SQLite snapshot, including committed WAL transactions."""
    target.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(str(source), timeout=20)) as src_conn:
        with closing(sqlite3.connect(str(target), timeout=20)) as dst_conn:
            src_conn.backup(dst_conn, pages=256, sleep=0.05)


def library_summary(payload: Any) -> dict[str, int]:
    if not isinstance(payload, dict):
        raise ValueError("library.json harus berisi objek JSON.")
    if any(key in payload for key in ("tracks", "releases", "collections")):
        tracks = payload.get("tracks", {})
        releases = payload.get("releases", [])
        collections = payload.get("collections", [])
        if not isinstance(tracks, dict) or not isinstance(releases, list) or not isinstance(collections, list):
            raise ValueError("Struktur library.json tidak valid: tracks harus objek; releases/collections harus array.")
    else:
        # Legacy format: the root object itself maps filenames to track metadata.
        tracks, releases, collections = payload, [], []
    return {"tracks": len(tracks), "releases": len(releases), "collections": len(collections)}


def validate_documents(source: Path) -> tuple[dict[str, Any], list[str]]:
    docs: dict[str, Any] = {}
    missing: list[str] = []
    for filename, key in DOCUMENTS.items():
        path = source / filename
        if not path.is_file():
            missing.append(filename)
            continue
        try:
            payload = read_json(path)
        except (OSError, json.JSONDecodeError) as exc:
            raise ValueError(f"{filename} tidak dapat dibaca sebagai JSON: {exc}") from exc
        if key == "site" and not isinstance(payload, dict):
            raise ValueError("site.json harus berisi objek JSON.")
        if key == "library":
            library_summary(payload)
        if key == "admin_credentials" and not isinstance(payload, dict):
            raise ValueError(".admin_credentials.json harus berisi objek JSON.")
        docs[key] = payload
    for required in ("site.json", "library.json"):
        if required in missing:
            raise ValueError(f"File sumber wajib tidak ditemukan: {required}")
    return docs, missing


def create_private_backup(source: Path, backup_root: Path) -> Path:
    """Archive source metadata/state before writes; never include .env or S3/DB keys."""
    backup_root.mkdir(parents=True, exist_ok=True)
    try:
        backup_root.chmod(0o700)
    except OSError:
        pass

    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    backup_path = backup_root / f"faln99_metadata_backup_{timestamp}.zip"
    manifest: dict[str, Any] = {
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "source_directory": str(source),
        "included_files": [],
        "excluded_files": [".env", ".env.*", "S3 credentials", "SUPABASE_DB_URL"],
        "note": "Keep this archive private. It may contain the admin password hash and local application secret key.",
    }
    present = [name for name in BACKUP_FILES if (source / name).is_file()]
    if not present:
        raise ValueError("Tidak ada file data yang dapat dicadangkan dari folder sumber.")

    try:
        with tempfile.TemporaryDirectory(prefix="faln99-meta-backup-") as tmpdir:
            temp_root = Path(tmpdir)
            staged: list[tuple[str, Path]] = []
            for name in present:
                original = source / name
                staged_path = temp_root / name.replace("/", "_")
                if name == "analytics.sqlite3":
                    copy_sqlite_consistent(original, staged_path)
                else:
                    staged_path.write_bytes(original.read_bytes())
                digest = hashlib.sha256(staged_path.read_bytes()).hexdigest()
                manifest["included_files"].append({"name": name, "size_bytes": staged_path.stat().st_size, "sha256": digest})
                staged.append((name, staged_path))

            manifest_path = temp_root / "backup_manifest.json"
            manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            with zipfile.ZipFile(backup_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
                for name, staged_path in staged:
                    archive.write(staged_path, arcname=name)
                archive.write(manifest_path, arcname="backup_manifest.json")
        try:
            backup_path.chmod(0o600)
        except OSError:
            pass
        return backup_path
    except Exception:
        backup_path.unlink(missing_ok=True)
        raise


def get_existing_analytics(store: PostgresStore, rows: list[tuple[str, str, str, str, int]]) -> dict[tuple[str, str, str, str], int]:
    if not rows:
        return {}
    first_day = min(row[0] for row in rows)
    loaded = store.read_analytics(first_day)
    return {
        (str(row["day"]), str(row["event_type"]), str(row["item_id"]), str(row["label"])): int(row["count"])
        for row in loaded
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Safely back up and migrate FALN99 JSON metadata and SQLite analytics to Supabase PostgreSQL."
    )
    parser.add_argument("--source", required=True, help="Folder instalasi FALN99 lama berisi site.json dan library.json.")
    parser.add_argument("--dry-run", action="store_true", help="Check source and target without writing or creating a backup.")
    parser.add_argument("--overwrite", action="store_true", help="Replace conflicting documents/analytics values in Supabase.")
    parser.add_argument("--yes", action="store_true", help="Skip the interactive confirmation after review.")
    parser.add_argument("--backup-dir", default=str(BASE_DIR / "migration_backups"), help="Folder untuk arsip backup privat sebelum migrasi.")
    args = parser.parse_args()

    source = Path(args.source).expanduser().resolve()
    if not source.is_dir():
        print(f"ERROR: Folder sumber tidak ditemukan: {source}")
        return 2
    if source == BASE_DIR.resolve():
        print("ERROR: Folder sumber menunjuk ke paket migrasi ini. Pilih folder instalasi FALN99 lama yang berisi data sebenarnya.")
        return 2

    dsn = os.environ.get("SUPABASE_DB_URL", "").strip()
    if not dsn:
        print("ERROR: SUPABASE_DB_URL belum diisi di .env pada folder paket migrasi.")
        return 2

    try:
        docs, missing = validate_documents(source)
        library_counts = library_summary(docs["library"])
        analytics_path = source / "analytics.sqlite3"
        analytics = read_analytics(analytics_path)
    except (OSError, sqlite3.Error, ValueError) as exc:
        print(f"ERROR: Pemeriksaan sumber gagal: {exc}")
        return 2

    music_dir = source / "music"
    covers_dir = source / "static" / "covers"
    audio_count = sum(1 for p in music_dir.iterdir() if p.is_file()) if music_dir.is_dir() else 0
    cover_count = sum(1 for p in covers_dir.iterdir() if p.is_file()) if covers_dir.is_dir() else 0

    print("=" * 66)
    print("FALN99 — SUPABASE METADATA MIGRATION")
    print("=" * 66)
    print(f"Sumber data             : {source}")
    print(f"Artist                  : {docs['site'].get('artist_name', '(tidak diketahui)')}")
    print(f"Track metadata          : {library_counts['tracks']}")
    print(f"Album/EP/Single         : {library_counts['releases']}")
    print(f"Koleksi tematik         : {library_counts['collections']}")
    print(f"File audio lokal        : {audio_count} (hanya dihitung, belum dipindah)")
    print(f"File artwork lokal      : {cover_count} (hanya dihitung, belum dipindah)")
    print(f"Agregat analitik SQLite : {len(analytics)}")
    print(f"File opsional hilang    : {', '.join(missing) or '(tidak ada)'}")
    if library_counts["tracks"] == 0 and audio_count > 0:
        print("PERINGATAN: file audio ditemukan tetapi library.json tidak memuat metadata track; lagu akan memakai metadata default.")
    if ".admin_credentials.json" in missing:
        print("PERINGATAN: akun admin lama tidak ditemukan; akun admin baru perlu dibuat setelah migrasi.")

    store = None
    try:
        store = PostgresStore(dsn)
        store.ensure_schema()
        store.healthcheck()
        print("\nLULUS — koneksi PostgreSQL dan skema target tersedia.")

        existing_docs: dict[str, Any] = {}
        for key in docs:
            existing = store.get_document(key)
            existing_docs[key] = existing
            if existing is None:
                status = "BELUM ADA — siap ditambahkan"
            elif existing == docs[key]:
                status = "SUDAH SAMA — tidak perlu ditulis ulang"
            elif args.overwrite:
                status = "BERBEDA — akan diganti karena --overwrite"
            else:
                status = "BERBEDA — akan dipertahankan; perlu tinjauan"
            print(f"TARGET {key:18}: {status}")

        existing_analytics = get_existing_analytics(store, analytics)
        analytics_conflicts = [
            row for row in analytics
            if (row[0], row[1], row[2], row[3]) in existing_analytics
            and existing_analytics[(row[0], row[1], row[2], row[3])] != row[4]
        ]
        print(f"Target agregat analitik : {len(existing_analytics)}")
        print(f"Konflik agregat         : {len(analytics_conflicts)}" + (" (akan ditimpa)" if args.overwrite else " (dipertahankan)"))

        if args.dry_run:
            print("\nDRY RUN — tidak ada data yang diubah dan backup belum dibuat.")
            return 0

        if not args.yes:
            print("\nSebelum migrasi, script akan membuat arsip backup privat berisi metadata, hash admin, secret lokal, dan snapshot SQLite.")
            print("Arsip backup TIDAK menyertakan .env, password database, atau S3 credentials.")
            answer = input("Ketik MIGRATE FALN99 untuk melanjutkan: ").strip()
            if answer != "MIGRATE FALN99":
                print("Dibatalkan. Tidak ada perubahan pada Supabase.")
                return 0

        backup_path = create_private_backup(source, Path(args.backup_dir).expanduser().resolve())
        print(f"BACKUP LULUS — {backup_path}")

        conflicts = 0
        migrated_docs = 0
        for key, payload in docs.items():
            existing = existing_docs[key]
            if existing is not None and existing != payload and not args.overwrite:
                print(f"CONFLICT {key}: target memiliki data berbeda; tidak ditimpa.")
                conflicts += 1
                continue
            if existing == payload:
                print(f"UNCHANGED {key}: isi target identik dengan sumber.")
                continue
            store.set_document(key, payload, overwrite=args.overwrite)
            verify = store.get_document(key)
            if verify != payload:
                print(f"FAILED {key}: verifikasi baca kembali tidak cocok.")
                conflicts += 1
            else:
                print(f"MIGRATED {key}: verifikasi baca kembali LULUS.")
                migrated_docs += 1

        analytics_inserted = store.migrate_analytics_rows(analytics, overwrite=args.overwrite)
        after_analytics = get_existing_analytics(store, analytics)
        analytics_verify_failures = [
            row for row in analytics
            if after_analytics.get((row[0], row[1], row[2], row[3])) != row[4]
        ]
        if analytics_verify_failures and not args.overwrite:
            # Existing conflicting values are intentionally preserved unless overwrite is explicit.
            conflicts += len(analytics_verify_failures)
        print(f"ANALYTICS: {analytics_inserted} agregat baru/terbarui; {len(analytics_verify_failures)} gagal cocok dengan sumber.")
        print(f"DOKUMEN: {migrated_docs} dipindahkan; konflik={conflicts}.")
        print("File sumber lokal tidak dihapus atau diubah.")
        print("Simpan backup secara aman; jangan unggah arsipnya ke chat atau repositori publik.")
        if conflicts:
            print("HASIL: SELESAI DENGAN KONFLIK. Periksa laporan sebelum beralih ke backend PostgreSQL.")
            return 3
        print("HASIL: MIGRASI METADATA SELESAI DAN TERVERIFIKASI.")
        return 0
    except Exception as exc:
        print(f"ERROR: Migrasi gagal: {exc}")
        return 1
    finally:
        if store:
            store.close()


if __name__ == "__main__":
    raise SystemExit(main())
