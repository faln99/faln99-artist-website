from __future__ import annotations

import argparse
from contextlib import closing
import os
import shutil
import sqlite3
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")
STATE_FILES = [
    "site.json",
    "library.json",
    ".secret_key",
    ".admin_credentials.json",
    "analytics.sqlite3",
]


def copy_sqlite_consistent(source: Path, target: Path) -> None:
    """Use SQLite's online backup API so committed WAL data is included."""
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(target.name + ".backup-tmp")
    temporary.unlink(missing_ok=True)
    try:
        with closing(sqlite3.connect(str(source), timeout=20)) as src_conn:
            with closing(sqlite3.connect(str(temporary), timeout=20)) as dst_conn:
                src_conn.backup(dst_conn, pages=256, sleep=0.05)
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Copy existing FALN99 configuration and private state into a persistent data directory."
    )
    parser.add_argument(
        "--destination",
        default=os.environ.get("FALN99_DATA_DIR", "").strip() or str(BASE_DIR),
        help="Destination data directory (defaults to FALN99_DATA_DIR or project folder).",
    )
    parser.add_argument("--overwrite", action="store_true", help="Replace existing destination files.")
    parser.add_argument("--source", default=str(BASE_DIR), help="Folder containing existing JSON/state files.")
    args = parser.parse_args()

    source_dir = Path(args.source).expanduser().resolve()
    destination = Path(args.destination).expanduser().resolve()
    if source_dir == destination:
        print("Source dan destination sama; tidak ada yang perlu disalin.")
        return 0
    destination.mkdir(parents=True, exist_ok=True)
    print(f"Source      : {source_dir}")
    print(f"Destination : {destination}")
    copied = skipped = missing = failed = 0

    for name in STATE_FILES:
        source = source_dir / name
        target = destination / name
        if not source.is_file():
            missing += 1
            continue
        if target.exists() and not args.overwrite:
            print(f"SKIP  {name} (target sudah ada; tidak ditimpa)")
            skipped += 1
            continue
        try:
            if name == "analytics.sqlite3":
                copy_sqlite_consistent(source, target)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                temporary = target.with_name(target.name + ".copy-tmp")
                shutil.copy2(source, temporary)
                os.replace(temporary, target)
            try:
                target.chmod(0o600)
            except OSError:
                pass
            print(f"COPY  {name}")
            copied += 1
        except (OSError, sqlite3.Error) as exc:
            print(f"FAILED {name}: {exc}")
            failed += 1

    # Only local mode needs these directories. Remote media is migrated separately.
    if os.environ.get("MEDIA_STORAGE", "local").strip().lower() == "local":
        for relative in ("music", "static/covers"):
            media_source = source_dir / relative
            target_dir = destination / relative
            if media_source.is_dir():
                target_dir.mkdir(parents=True, exist_ok=True)
                for source_file in media_source.rglob("*"):
                    if not source_file.is_file():
                        continue
                    relative_file = source_file.relative_to(media_source)
                    target_file = target_dir / relative_file
                    if target_file.exists() and not args.overwrite:
                        skipped += 1
                        continue
                    target_file.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(source_file, target_file)
                    copied += 1
                print(f"COPY  folder {relative}/ (mode aman: file tujuan yang sudah ada tidak ditimpa tanpa --overwrite)")

    print(f"\nSelesai. copied={copied}, skipped={skipped}, missing={missing}, failed={failed}.")
    print("Periksa isi folder tujuan sebelum menjalankan deployment.")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
