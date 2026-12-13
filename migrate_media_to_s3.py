from __future__ import annotations

import argparse
import hashlib
import json
import mimetypes
import os
import sys
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

AUDIO_EXTS = {".mp3", ".wav", ".ogg", ".oga", ".m4a", ".aac", ".flac", ".webm"}
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp"}
MAX_OBJECT_SIZE = 48_000_000  # Keep below the user's configured 50 MB bucket limit.
DEFAULT_PREFIX = "faln99"


@dataclass
class MediaItem:
    kind: str
    filename: str
    local_path: str
    key: str
    size_bytes: int
    sha256: str
    referenced_by_catalog: bool = True


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def read_library(path: Path) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("library.json harus berupa objek JSON.")
    if any(key in raw for key in ("tracks", "releases", "collections")):
        tracks = raw.get("tracks", {})
        releases = raw.get("releases", [])
        collections = raw.get("collections", [])
        if not isinstance(tracks, dict) or not isinstance(releases, list) or not isinstance(collections, list):
            raise ValueError("Struktur library.json tidak valid.")
    else:
        tracks, releases, collections = raw, [], []
    return tracks, releases, collections


def _cover_name(value: Any) -> str:
    return Path(str(value or "").replace("\\", "/")).name


def inventory_media(source_data: Path, prefix: str) -> tuple[list[MediaItem], list[MediaItem], list[str], list[str], list[str]]:
    library_path = source_data / "library.json"
    music_dir = source_data / "music"
    covers_dir = source_data / "static" / "covers"
    if not library_path.is_file():
        raise FileNotFoundError(f"library.json tidak ditemukan pada: {source_data}")
    if not music_dir.is_dir():
        raise FileNotFoundError(f"Folder music tidak ditemukan pada: {source_data}")

    track_meta, releases, collections = read_library(library_path)
    referenced_tracks = {str(name) for name in track_meta.keys() if str(name).strip()}

    audio_paths = sorted(
        [p for p in music_dir.iterdir() if p.is_file() and not p.name.startswith(".") and p.suffix.lower() in AUDIO_EXTS],
        key=lambda p: p.name.casefold(),
    )
    nested_audio = sorted(
        [str(p.relative_to(music_dir)) for p in music_dir.rglob("*") if p.is_file() and p.parent != music_dir and p.suffix.lower() in AUDIO_EXTS],
        key=str.casefold,
    )

    local_audio_names = {p.name for p in audio_paths}
    orphan_audio = sorted(local_audio_names - referenced_tracks, key=str.casefold)
    missing_audio = sorted(referenced_tracks - local_audio_names, key=str.casefold)

    audio_items: list[MediaItem] = []
    for path in audio_paths:
        referenced = path.name in referenced_tracks
        audio_items.append(MediaItem(
            kind="audio",
            filename=path.name,
            local_path=str(path),
            key=f"{prefix}/audio/{path.name}" if prefix else f"audio/{path.name}",
            size_bytes=path.stat().st_size,
            sha256=sha256_file(path),
            referenced_by_catalog=referenced,
        ))

    cover_names: set[str] = set()
    for meta in track_meta.values():
        if isinstance(meta, dict):
            name = _cover_name(meta.get("cover"))
            if name:
                cover_names.add(name)
    for collection in [*releases, *collections]:
        if isinstance(collection, dict):
            name = _cover_name(collection.get("cover"))
            if name:
                cover_names.add(name)

    cover_paths: dict[str, Path] = {}
    if covers_dir.is_dir():
        for path in covers_dir.iterdir():
            if path.is_file() and not path.name.startswith(".") and path.suffix.lower() in IMAGE_EXTS:
                cover_paths[path.name] = path

    # If catalog metadata explicitly refers to the master artwork stored under static/images,
    # include a copy in the remote covers prefix so the existing /media/covers route can serve it.
    master_path = source_data / "static" / "images" / "faln99-master-artwork.webp"
    if "faln99-master-artwork.webp" in cover_names and master_path.is_file():
        cover_paths.setdefault(master_path.name, master_path)

    missing_covers = sorted(cover_names - set(cover_paths), key=str.casefold)
    cover_items: list[MediaItem] = []
    for name, path in sorted(cover_paths.items(), key=lambda pair: pair[0].casefold()):
        cover_items.append(MediaItem(
            kind="cover",
            filename=name,
            local_path=str(path),
            key=f"{prefix}/covers/{name}" if prefix else f"covers/{name}",
            size_bytes=path.stat().st_size,
            sha256=sha256_file(path),
            referenced_by_catalog=name in cover_names,
        ))

    return audio_items, cover_items, orphan_audio, missing_audio, [*missing_covers, *(f"NESTED_AUDIO:{x}" for x in nested_audio)]


def build_s3_client():
    endpoint = os.environ.get("S3_ENDPOINT_URL", "").strip()
    bucket = os.environ.get("S3_BUCKET", "").strip()
    access = os.environ.get("S3_ACCESS_KEY_ID", "").strip()
    secret = os.environ.get("S3_SECRET_ACCESS_KEY", "").strip()
    region = os.environ.get("S3_REGION", "auto").strip() or "auto"
    if not all((endpoint, bucket, access, secret)):
        raise RuntimeError("Lengkapi S3_ENDPOINT_URL, S3_BUCKET, S3_ACCESS_KEY_ID, dan S3_SECRET_ACCESS_KEY di .env.")
    try:
        import boto3
        from botocore.config import Config
    except ImportError as exc:
        raise RuntimeError("Dependensi boto3 belum tersedia. Jalankan pip install -r requirements-cloud.txt.") from exc
    client = boto3.client(
        "s3",
        endpoint_url=endpoint,
        region_name=region,
        aws_access_key_id=access,
        aws_secret_access_key=secret,
        aws_session_token=os.environ.get("S3_SESSION_TOKEN") or None,
        config=Config(
            signature_version="s3v4",
            retries={"max_attempts": 3, "mode": "standard"},
            connect_timeout=8,
            read_timeout=60,
            s3={"addressing_style": os.environ.get("S3_ADDRESSING_STYLE", "auto")},
        ),
    )
    return client, bucket


def is_not_found(exc: Exception) -> bool:
    response = getattr(exc, "response", {}) or {}
    code = str((response.get("Error") or {}).get("Code", ""))
    status = (response.get("ResponseMetadata") or {}).get("HTTPStatusCode")
    return code in {"404", "NoSuchKey", "NotFound"} or status == 404


def remote_sha256(client: Any, bucket: str, key: str) -> tuple[int, str]:
    response = client.get_object(Bucket=bucket, Key=key)
    body = response["Body"]
    digest = hashlib.sha256()
    size = 0
    try:
        while True:
            chunk = body.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
            size += len(chunk)
    finally:
        body.close()
    return size, digest.hexdigest()


def existing_object_state(client: Any, bucket: str, item: MediaItem) -> str:
    try:
        head = client.head_object(Bucket=bucket, Key=item.key)
    except Exception as exc:
        if is_not_found(exc):
            return "MISSING"
        raise
    remote_size = int(head.get("ContentLength", -1))
    if remote_size != item.size_bytes:
        return f"CONFLICT_SIZE(remote={remote_size},local={item.size_bytes})"
    remote_size, remote_hash = remote_sha256(client, bucket, item.key)
    if remote_size == item.size_bytes and remote_hash == item.sha256:
        return "IDENTICAL"
    return "CONFLICT_HASH"


def list_remote_keys(client: Any, bucket: str, prefixes: Iterable[str]) -> set[str]:
    found: set[str] = set()
    paginator = client.get_paginator("list_objects_v2")
    for prefix in prefixes:
        for page in paginator.paginate(Bucket=bucket, Prefix=prefix):
            for item in page.get("Contents", []) or []:
                key = str(item.get("Key") or "")
                if key:
                    found.add(key)
    return found


def content_type_for(item: MediaItem) -> str:
    guessed = mimetypes.guess_type(item.filename)[0]
    if item.kind == "audio" and item.filename.lower().endswith(".mp3"):
        return "audio/mpeg"
    return guessed or "application/octet-stream"


def upload_and_verify(client: Any, bucket: str, item: MediaItem) -> None:
    from boto3.s3.transfer import TransferConfig

    path = Path(item.local_path)
    extra = {
        "ContentType": content_type_for(item),
        "Metadata": {"sha256": item.sha256, "faln99-kind": item.kind},
    }
    if item.kind == "cover":
        extra["CacheControl"] = "public, max-age=3600"
    client.upload_file(
        str(path), bucket, item.key,
        ExtraArgs=extra,
        Config=TransferConfig(multipart_threshold=100 * 1024 * 1024, max_concurrency=1, use_threads=False),
    )
    head = client.head_object(Bucket=bucket, Key=item.key)
    if int(head.get("ContentLength", -1)) != item.size_bytes:
        raise RuntimeError("ukuran hasil upload tidak cocok")
    size, digest = remote_sha256(client, bucket, item.key)
    if size != item.size_bytes or digest != item.sha256:
        raise RuntimeError("SHA-256 hasil unduh ulang tidak cocok")


def write_manifest(items: list[MediaItem], results: list[dict[str, Any]], report_dir: Path) -> Path:
    report_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    path = report_dir / f"faln99_media_migration_{stamp}.json"
    payload = {
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "bucket": os.environ.get("S3_BUCKET", ""),
        "prefix": os.environ.get("S3_KEY_PREFIX", DEFAULT_PREFIX).strip("/"),
        "items": [asdict(item) for item in items],
        "results": results,
        "note": "Manifest contains filenames, object keys, sizes and hashes; keep private if filenames are sensitive.",
    }
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    try:
        path.chmod(0o600)
    except OSError:
        pass
    return path


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Safely migrate FALN99 local audio/covers to private Supabase S3 storage.")
    parser.add_argument("--source-data", required=True, help="Folder data lokal berisi library.json, music/, static/covers/.")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--execute", action="store_true", help="Perform uploads. Requires explicit confirmation.")
    mode.add_argument("--dry-run", action="store_true", help="Explicit read-only inventory/check. This is also the default when --execute is omitted.")
    parser.add_argument("--include-orphans", action="store_true", help="Include local audio files not referenced by library.json.")
    parser.add_argument("--overwrite", action="store_true", help="Replace objects only after explicit confirmation; normally avoid this.")
    parser.add_argument("--report-dir", default=str(BASE_DIR / "migration_reports"), help="Local directory for private migration manifests.")
    return parser


def main() -> int:
    args = build_arg_parser().parse_args()

    source = Path(args.source_data).expanduser().resolve()
    if not source.is_dir() or source == BASE_DIR.resolve():
        print("ERROR: --source-data harus menunjuk ke folder instalasi lama yang berisi data asli, bukan paket baru.")
        return 2
    if args.include_orphans and not args.execute:
        print("INFO: --include-orphans hanya berpengaruh bersama --execute; dry-run tetap menampilkan file orphan.")
    if args.overwrite and not args.execute:
        print("ERROR: --overwrite hanya boleh digunakan bersama --execute.")
        return 2

    prefix = os.environ.get("S3_KEY_PREFIX", DEFAULT_PREFIX).strip().strip("/")
    try:
        audio, covers, orphan_names, missing_audio, missing_cover_or_nested = inventory_media(source, prefix)
        client, bucket = build_s3_client()
    except Exception as exc:
        print(f"ERROR: {exc}")
        return 2

    referenced_audio = [item for item in audio if item.referenced_by_catalog]
    orphan_audio_items = [item for item in audio if not item.referenced_by_catalog]
    chosen_audio = audio if args.include_orphans else referenced_audio
    chosen_items = [*chosen_audio, *covers]

    print("=" * 68)
    print("FALN99 — SUPABASE MEDIA MIGRATION")
    print("=" * 68)
    print(f"Sumber data              : {source}")
    print(f"Bucket                   : {bucket} (private; object API only)")
    print(f"Key prefix               : {prefix or '(root)'}")
    print(f"Audio lokal              : {len(audio)}")
    print(f"  Direferensikan katalog : {len(referenced_audio)}")
    print(f"  Belum terdaftar        : {len(orphan_audio_items)}")
    print(f"Artwork lokal            : {len(covers)}")
    print(f"Ukuran upload terpilih   : {sum(i.size_bytes for i in chosen_items):,} bytes")
    if orphan_names:
        print("FILE AUDIO BELUM TERDAFTAR (tidak diunggah secara default):")
        for name in orphan_names:
            print(f"  - {name}")
    if missing_audio:
        print("PERINGATAN — metadata merujuk audio yang tidak ditemukan:")
        for name in missing_audio:
            print(f"  - {name}")
    if missing_cover_or_nested:
        print("PERINGATAN — referensi artwork hilang / audio bersarang yang belum didukung:")
        for name in missing_cover_or_nested:
            print(f"  - {name}")

    over_limit = [item for item in chosen_items if item.size_bytes <= 0 or item.size_bytes > MAX_OBJECT_SIZE]
    if over_limit:
        print("ERROR — file kosong atau melebihi batas aman 48,000,000 bytes:")
        for item in over_limit:
            print(f"  - {item.filename}: {item.size_bytes:,} bytes")
        return 2

    try:
        remote_keys = list_remote_keys(client, bucket, [f"{prefix}/audio/" if prefix else "audio/", f"{prefix}/covers/" if prefix else "covers/"])
        expected_keys = {item.key for item in chosen_items}
        unexpected_remote = sorted(remote_keys - expected_keys, key=str.casefold)
        if unexpected_remote:
            print("PERINGATAN — objek sudah ada di prefix tujuan tetapi tidak termasuk rencana lokal:")
            for key in unexpected_remote:
                print(f"  - {key}")
            print("Jangan aktifkan MEDIA_STORAGE=s3 sebelum objek tambahan ini ditinjau; seluruh objek audio pada prefix akan terlihat oleh katalog.")

        missing_cover_refs = [item for item in missing_cover_or_nested if not item.startswith("NESTED_AUDIO:")]
        nested_audio = [item.removeprefix("NESTED_AUDIO:") for item in missing_cover_or_nested if item.startswith("NESTED_AUDIO:")]
        if args.execute and (missing_audio or missing_cover_refs or nested_audio or unexpected_remote):
            print("ERROR: Upload dibatalkan karena inventaris belum bersih.")
            print("Selesaikan referensi audio/artwork yang hilang, file audio bersarang, atau object remote tambahan terlebih dahulu.")
            print("Tidak ada objek yang diunggah atau dihapus.")
            return 3

        states: dict[str, str] = {}
        for item in chosen_items:
            state = existing_object_state(client, bucket, item)
            states[item.key] = state
            print(f"{state:22} {item.filename} ({item.size_bytes:,} bytes) -> {item.key}")

        conflicts = [item for item in chosen_items if states[item.key].startswith("CONFLICT")]
        missing = [item for item in chosen_items if states[item.key] == "MISSING"]
        identical = [item for item in chosen_items if states[item.key] == "IDENTICAL"]

        if not args.execute:
            print("\nDRY-RUN SELESAI — tidak ada objek yang diunggah, ditimpa, atau dihapus.")
            print(f"Ringkasan: perlu upload={len(missing)}, sudah identik={len(identical)}, konflik={len(conflicts)}.")
            if orphan_audio_items:
                print("Tinjau nama file audio yang belum terdaftar sebelum memutuskan apakah perlu --include-orphans.")
            if unexpected_remote:
                print("Tinjau objek remote tambahan sebelum mengaktifkan penyimpanan S3 pada website.")
            return 1 if conflicts else 0

        if conflicts and not args.overwrite:
            print("ERROR: ada konflik object. Tidak ada file yang diunggah. Periksa dahulu; jangan gunakan --overwrite secara otomatis.")
            return 3
        if args.overwrite:
            phrase = "OVERWRITE FALN99 MEDIA"
        else:
            phrase = "UPLOAD FALN99 MEDIA"
        print(f"\nPerintah ini akan mengunggah {len(missing)} objek baru dan melewati {len(identical)} objek identik.")
        if conflicts:
            print(f"PERINGATAN: {len(conflicts)} objek berbeda akan ditimpa karena --overwrite.")
        answer = input(f"Ketik tepat '{phrase}' untuk melanjutkan: ").strip()
        if answer != phrase:
            print("Dibatalkan. Tidak ada objek yang diunggah atau dihapus.")
            return 0

        results: list[dict[str, Any]] = []
        failures = 0
        for item in chosen_items:
            state = states[item.key]
            if state == "IDENTICAL":
                results.append({"key": item.key, "status": "IDENTICAL_SKIP", "sha256": item.sha256, "size_bytes": item.size_bytes})
                continue
            if state.startswith("CONFLICT") and not args.overwrite:
                results.append({"key": item.key, "status": "CONFLICT_SKIP", "sha256": item.sha256, "size_bytes": item.size_bytes})
                failures += 1
                continue
            try:
                upload_and_verify(client, bucket, item)
                print(f"UPLOADED+VERIFIED {item.filename}")
                results.append({"key": item.key, "status": "UPLOADED_VERIFIED", "sha256": item.sha256, "size_bytes": item.size_bytes})
            except Exception as exc:
                print(f"FAILED {item.filename}: {exc}")
                results.append({"key": item.key, "status": "FAILED", "error": str(exc), "sha256": item.sha256, "size_bytes": item.size_bytes})
                failures += 1

        manifest = write_manifest(chosen_items, results, Path(args.report_dir).expanduser().resolve())
        print(f"Manifest privat: {manifest}")
        print(f"Ringkasan: verified={sum(1 for x in results if x['status'] in {'IDENTICAL_SKIP', 'UPLOADED_VERIFIED'})}, failed={failures}.")
        if failures:
            print("HASIL: MEDIA MIGRATION SELESAI DENGAN KEGAGALAN. Jangan aktifkan MEDIA_STORAGE=s3 sebelum masalah diperiksa.")
            return 1
        print("HASIL: SELURUH OBJEK TERPILIH TERVERIFIKASI DENGAN UKURAN DAN SHA-256.")
        print("File lokal tidak dihapus, diubah nama, atau dipindahkan.")
        return 0
    except Exception as exc:
        print(f"ERROR: Pemeriksaan S3 gagal: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
