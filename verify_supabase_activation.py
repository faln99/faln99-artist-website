from __future__ import annotations

"""Read-only end-to-end verifier for the FALN99 Supabase-backed local app.

This script never uploads, overwrites, or deletes database rows or object-storage files.
It compares the local source installation with Supabase PostgreSQL and the private S3 bucket,
then checks representative byte ranges for every audio object.
"""

import argparse
import hashlib
import json
import os
import sqlite3
import sys
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

AUDIO_EXTS = {".mp3", ".wav", ".ogg", ".oga", ".m4a", ".aac", ".flac", ".webm"}
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp"}
DOCUMENTS = {
    "site.json": "site",
    "library.json": "library",
    ".admin_credentials.json": "admin_credentials",
}


class VerificationError(RuntimeError):
    pass


def canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def load_json_file(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def library_parts(raw: Any) -> tuple[dict[str, Any], list[Any], list[Any]]:
    if not isinstance(raw, dict):
        raise VerificationError("library.json bukan objek JSON.")
    if any(key in raw for key in ("tracks", "releases", "collections")):
        tracks = raw.get("tracks", {})
        releases = raw.get("releases", [])
        collections = raw.get("collections", [])
    else:
        tracks, releases, collections = raw, [], []
    if not isinstance(tracks, dict) or not isinstance(releases, list) or not isinstance(collections, list):
        raise VerificationError("Struktur library.json tidak valid.")
    return tracks, releases, collections


def sha256_path(path: Path) -> tuple[int, str]:
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
            size += len(chunk)
    return size, digest.hexdigest()


def sample_ranges(size: int, window: int = 32 * 1024) -> list[tuple[int, int]]:
    """Return distinct beginning, middle and ending inclusive ranges."""
    if size <= 0:
        return []
    width = min(window, size)
    candidates = [
        (0, width - 1),
        (max(0, (size // 2) - (width // 2)), min(size - 1, (size // 2) + (width // 2) - 1)),
        (max(0, size - width), size - 1),
    ]
    result: list[tuple[int, int]] = []
    for item in candidates:
        if item not in result:
            result.append(item)
    return result


def collect_local_media(source: Path, library: Any) -> tuple[dict[str, Path], dict[str, Path], list[str], list[str]]:
    tracks, releases, collections = library_parts(library)
    music_dir = source / "music"
    covers_dir = source / "static" / "covers"
    if not music_dir.is_dir():
        raise VerificationError("Folder music tidak ditemukan pada folder sumber.")

    nested_audio = [
        str(path.relative_to(music_dir))
        for path in music_dir.rglob("*")
        if path.is_file() and path.parent != music_dir and path.suffix.lower() in AUDIO_EXTS
    ]
    audio = {
        path.name: path
        for path in music_dir.iterdir()
        if path.is_file() and not path.name.startswith(".") and path.suffix.lower() in AUDIO_EXTS
    }
    referenced_audio = {str(name) for name in tracks.keys() if str(name).strip()}
    orphan_audio = sorted(set(audio) - referenced_audio, key=str.casefold)
    missing_audio = sorted(referenced_audio - set(audio), key=str.casefold)

    covers: dict[str, Path] = {}
    if covers_dir.is_dir():
        covers = {
            path.name: path
            for path in covers_dir.iterdir()
            if path.is_file() and not path.name.startswith(".") and path.suffix.lower() in IMAGE_EXTS
        }

    referenced_covers: set[str] = set()
    for metadata in tracks.values():
        if isinstance(metadata, dict) and metadata.get("cover"):
            referenced_covers.add(Path(str(metadata["cover"]).replace("\\", "/")).name)
    for item in [*releases, *collections]:
        if isinstance(item, dict) and item.get("cover"):
            referenced_covers.add(Path(str(item["cover"]).replace("\\", "/")).name)

    master_name = "faln99-master-artwork.webp"
    master_path = source / "static" / "images" / master_name
    if master_name in referenced_covers and master_path.is_file():
        covers.setdefault(master_name, master_path)
    missing_covers = sorted(referenced_covers - set(covers), key=str.casefold)
    return audio, covers, orphan_audio + [f"NESTED:{name}" for name in nested_audio], missing_audio + [f"COVER:{name}" for name in missing_covers]


def read_sqlite_analytics(source: Path) -> dict[tuple[str, str, str, str], int]:
    path = source / "analytics.sqlite3"
    if not path.is_file():
        return {}
    uri = f"file:{path.as_posix()}?mode=ro"
    with sqlite3.connect(uri, uri=True, timeout=10) as conn:
        exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='analytics_daily'"
        ).fetchone()
        if not exists:
            return {}
        rows = conn.execute(
            "SELECT day, event_type, item_id, label, count FROM analytics_daily ORDER BY day, event_type, item_id, label"
        ).fetchall()
    return {
        (str(day), str(event), str(item), str(label)): int(count)
        for day, event, item, label, count in rows
    }


def connect_postgres(dsn: str):
    try:
        import psycopg
    except ImportError as exc:  # pragma: no cover - environment-specific
        raise VerificationError("Dependensi psycopg belum tersedia. Jalankan run_windows.bat atau pip install -r requirements-cloud.txt.") from exc
    try:
        return psycopg.connect(dsn, connect_timeout=10, sslmode="require")
    except Exception as exc:  # do not print a DSN or password
        raise VerificationError("Koneksi PostgreSQL gagal. Periksa SUPABASE_DB_URL dan status project Supabase.") from exc


def verify_postgres(source: Path, local_docs: dict[str, Any], local_analytics: dict[tuple[str, str, str, str], int]) -> tuple[int, int]:
    dsn = os.environ.get("SUPABASE_DB_URL", "").strip()
    if not dsn:
        raise VerificationError("SUPABASE_DB_URL belum diisi pada .env.")

    conn = connect_postgres(dsn)
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT 1")
            if cur.fetchone()[0] != 1:
                raise VerificationError("Query PostgreSQL dasar tidak mengembalikan hasil yang diharapkan.")

            cur.execute(
                """
                SELECT c.relname, c.relrowsecurity
                FROM pg_class c
                JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = 'public'
                  AND c.relname IN ('faln99_documents', 'faln99_analytics_daily')
                """
            )
            rls_rows = {str(name): bool(enabled) for name, enabled in cur.fetchall()}
            expected_tables = {"faln99_documents", "faln99_analytics_daily"}
            if set(rls_rows) != expected_tables or not all(rls_rows.values()):
                raise VerificationError("Tabel target belum lengkap atau RLS belum aktif pada semua tabel FALN99.")

            cur.execute(
                """
                SELECT COUNT(*)
                FROM pg_policies
                WHERE schemaname = 'public'
                  AND tablename IN ('faln99_documents', 'faln99_analytics_daily')
                """
            )
            policy_count = int(cur.fetchone()[0])
            if policy_count != 0:
                raise VerificationError(f"Ditemukan {policy_count} policy pada tabel FALN99; pemeriksaan mengharapkan 0 policy publik.")

            cur.execute(
                "SELECT document_key, payload FROM public.faln99_documents WHERE document_key = ANY(%s)",
                (list(local_docs.keys()),),
            )
            target_docs = {str(key): payload for key, payload in cur.fetchall()}
            for key, local_value in local_docs.items():
                if key not in target_docs:
                    raise VerificationError(f"Dokumen '{key}' tidak ditemukan di PostgreSQL.")
                cloud_value = target_docs[key]
                if isinstance(cloud_value, str):
                    cloud_value = json.loads(cloud_value)
                if canonical_json(cloud_value) != canonical_json(local_value):
                    raise VerificationError(f"Dokumen '{key}' berbeda dari sumber lokal.")

            cur.execute(
                "SELECT day, event_type, item_id, label, count FROM public.faln99_analytics_daily ORDER BY day, event_type, item_id, label"
            )
            target_analytics = {
                (str(day), str(event), str(item), str(label)): int(count)
                for day, event, item, label, count in cur.fetchall()
            }
            if target_analytics != local_analytics:
                raise VerificationError("Agregat analitik PostgreSQL berbeda dari snapshot SQLite lokal.")
            return len(target_docs), len(target_analytics)
    finally:
        conn.close()


def make_s3_client():
    endpoint = os.environ.get("S3_ENDPOINT_URL", "").strip()
    bucket = os.environ.get("S3_BUCKET", "").strip()
    access = os.environ.get("S3_ACCESS_KEY_ID", "").strip()
    secret = os.environ.get("S3_SECRET_ACCESS_KEY", "").strip()
    region = os.environ.get("S3_REGION", "auto").strip() or "auto"
    if not all((endpoint, bucket, access, secret)):
        raise VerificationError("Konfigurasi S3 belum lengkap di .env. Kredensial tidak ditampilkan.")
    try:
        import boto3
        from botocore.config import Config
    except ImportError as exc:  # pragma: no cover - environment-specific
        raise VerificationError("Dependensi boto3 belum tersedia. Jalankan run_windows.bat atau pip install -r requirements-cloud.txt.") from exc
    try:
        client = boto3.client(
            "s3",
            endpoint_url=endpoint,
            region_name=region,
            aws_access_key_id=access,
            aws_secret_access_key=secret,
            aws_session_token=os.environ.get("S3_SESSION_TOKEN", "").strip() or None,
            config=Config(
                signature_version="s3v4",
                retries={"max_attempts": 3, "mode": "standard"},
                connect_timeout=8,
                read_timeout=60,
                s3={"addressing_style": os.environ.get("S3_ADDRESSING_STYLE", "path").strip() or "path"},
            ),
        )
        return client, bucket
    except Exception as exc:  # do not print any credentials
        raise VerificationError("Inisialisasi klien Supabase Storage gagal. Periksa endpoint dan kredensial S3.") from exc


def list_prefix_keys(client: Any, bucket: str, prefix: str) -> set[str]:
    found: set[str] = set()
    paginator = client.get_paginator("list_objects_v2")
    for page in paginator.paginate(Bucket=bucket, Prefix=prefix):
        for entry in page.get("Contents", []) or []:
            key = str(entry.get("Key") or "")
            if key:
                found.add(key)
    return found


def verify_object(client: Any, bucket: str, key: str, path: Path, *, test_ranges: bool) -> tuple[int, int]:
    local_size, local_sha = sha256_path(path)
    head = client.head_object(Bucket=bucket, Key=key)
    remote_size = int(head.get("ContentLength", -1))
    if remote_size != local_size:
        raise VerificationError(f"Ukuran objek berbeda: {key}")

    response = client.get_object(Bucket=bucket, Key=key)
    body = response["Body"]
    digest = hashlib.sha256()
    total = 0
    try:
        while True:
            block = body.read(1024 * 1024)
            if not block:
                break
            digest.update(block)
            total += len(block)
    finally:
        body.close()
    if total != local_size or digest.hexdigest() != local_sha:
        raise VerificationError(f"SHA-256 atau ukuran GET penuh berbeda: {key}")

    ranges_checked = 0
    if test_ranges:
        with path.open("rb") as local:
            for start, end in sample_ranges(local_size):
                length = end - start + 1
                remote_response = client.get_object(Bucket=bucket, Key=key, Range=f"bytes={start}-{end}")
                range_body = remote_response["Body"]
                try:
                    remote_data = range_body.read(length + 1)[:length]
                finally:
                    range_body.close()
                local.seek(start)
                local_data = local.read(length)
                if len(remote_data) != length or remote_data != local_data:
                    raise VerificationError(f"Byte-range GET berbeda: {key} bytes={start}-{end}")
                ranges_checked += 1
    return local_size, ranges_checked


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Read-only comparison of FALN99 local source, Supabase PostgreSQL, and private object storage."
    )
    parser.add_argument("--source", required=True, help="Folder sumber lama yang berisi site.json, library.json, music, dan static/covers.")
    args = parser.parse_args()
    source = Path(args.source).expanduser().resolve()

    print("=" * 68)
    print("FALN99 — SUPABASE CLOUD ACTIVATION VERIFICATION (READ-ONLY)")
    print("=" * 68)
    print(f"Sumber lokal : {source}")
    print("Mode         : READ-ONLY — tidak upload, tidak overwrite, tidak delete")

    if not source.is_dir():
        print("GAGAL — folder sumber tidak ditemukan.")
        return 2
    if os.environ.get("DATA_BACKEND", "").strip().lower() != "postgres":
        print("GAGAL — atur DATA_BACKEND=postgres pada .env sebelum verifikasi.")
        return 2
    if os.environ.get("MEDIA_STORAGE", "").strip().lower() != "s3":
        print("GAGAL — atur MEDIA_STORAGE=s3 pada .env sebelum verifikasi.")
        return 2

    try:
        local_docs: dict[str, Any] = {}
        for filename, key in DOCUMENTS.items():
            path = source / filename
            if not path.is_file():
                raise VerificationError(f"Dokumen sumber {filename} tidak ditemukan; hentikan untuk mencegah verifikasi parsial.")
            local_docs[key] = load_json_file(path)
        if not isinstance(local_docs["site"], dict) or not isinstance(local_docs["admin_credentials"], dict):
            raise VerificationError("Struktur site.json atau admin_credentials tidak valid.")
        local_analytics = read_sqlite_analytics(source)
        audio, covers, orphan_audio, missing_items = collect_local_media(source, local_docs["library"])
        if orphan_audio:
            raise VerificationError("Ada audio tanpa metadata atau audio bersarang yang perlu ditinjau: " + ", ".join(orphan_audio))
        if missing_items:
            raise VerificationError("Ada referensi audio/artwork katalog yang tidak memiliki file sumber: " + ", ".join(missing_items))
        if not audio:
            raise VerificationError("Tidak ditemukan file audio pada folder sumber.")

        print(f"Artist       : {local_docs['site'].get('artist_name', '(tidak diketahui)')}")
        print(f"Audio sumber : {len(audio)}")
        print(f"Artwork      : {len(covers)}")
        print(f"Agregat lokal: {len(local_analytics)}")

        print("\n[1/3] Membandingkan PostgreSQL...")
        doc_count, analytics_count = verify_postgres(source, local_docs, local_analytics)
        print(f"      LULUS — {doc_count} dokumen sama persis dengan sumber lokal.")
        print(f"      LULUS — {analytics_count} agregat analitik sama persis.")
        print("      LULUS — RLS aktif pada kedua tabel; policy count = 0.")

        print("\n[2/3] Memeriksa daftar objek Supabase Storage...")
        client, bucket = make_s3_client()
        prefix = os.environ.get("S3_KEY_PREFIX", "faln99").strip().strip("/")
        audio_prefix = f"{prefix}/audio/" if prefix else "audio/"
        cover_prefix = f"{prefix}/covers/" if prefix else "covers/"
        remote_audio = list_prefix_keys(client, bucket, audio_prefix)
        remote_covers = list_prefix_keys(client, bucket, cover_prefix)
        expected_audio = {audio_prefix + name for name in audio}
        expected_covers = {cover_prefix + name for name in covers}
        missing_audio_keys = sorted(expected_audio - remote_audio)
        missing_cover_keys = sorted(expected_covers - remote_covers)
        extra_audio_keys = sorted(remote_audio - expected_audio)
        extra_cover_keys = sorted(remote_covers - expected_covers)
        if missing_audio_keys or missing_cover_keys:
            raise VerificationError("Objek katalog belum lengkap di bucket: " + ", ".join(missing_audio_keys + missing_cover_keys))
        if extra_audio_keys or extra_cover_keys:
            print("      PERINGATAN — ada objek ekstra yang tidak ada pada folder sumber; tidak ada objek yang dihapus.")
            for key in extra_audio_keys + extra_cover_keys:
                print(f"        EXTRA {key}")
        print(f"      LULUS — audio: {len(remote_audio)} objek; artwork: {len(remote_covers)} objek.")

        print("\n[3/3] Memverifikasi ukuran, SHA-256, dan byte-range...")
        total_ranges = 0
        total_objects = 0
        for filename, path in sorted(audio.items(), key=lambda pair: pair[0].casefold()):
            key = audio_prefix + filename
            size, ranges = verify_object(client, bucket, key, path, test_ranges=True)
            total_ranges += ranges
            total_objects += 1
            print(f"      LULUS — audio {filename}: {size:,} bytes, SHA-256 cocok, {ranges} range cocok.")
        for filename, path in sorted(covers.items(), key=lambda pair: pair[0].casefold()):
            key = cover_prefix + filename
            size, _ = verify_object(client, bucket, key, path, test_ranges=False)
            total_objects += 1
            print(f"      LULUS — artwork {filename}: {size:,} bytes, SHA-256 cocok.")

        print("\nHASIL: VERIFIKASI CLOUD FALN99 LULUS.")
        print(f"Objek terverifikasi: {total_objects}; byte-range cocok: {total_ranges}.")
        print("Tidak ada data database atau objek storage yang diubah.")
        return 0
    except VerificationError as exc:
        print(f"\nGAGAL — {exc}")
        print("Tidak ada operasi tulis atau penghapusan yang dilakukan.")
        return 1
    except Exception:
        print("\nGAGAL — terjadi kesalahan saat verifikasi. Periksa koneksi jaringan dan kredensial lokal; rahasia tidak ditampilkan.")
        print("Tidak ada operasi tulis atau penghapusan yang dilakukan.")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
