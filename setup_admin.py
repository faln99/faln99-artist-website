from __future__ import annotations

import getpass
import json
import os
import re
from pathlib import Path

from werkzeug.security import generate_password_hash
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")
DATA_DIR = Path(os.environ.get("FALN99_DATA_DIR", "").strip() or str(BASE_DIR)).expanduser().resolve()
CREDENTIALS_FILE = DATA_DIR / ".admin_credentials.json"
DATA_BACKEND = os.environ.get("DATA_BACKEND", "local").strip().lower()


def read_existing() -> dict:
    if DATA_BACKEND == "postgres":
        from postgres_store import PostgresStore
        store = PostgresStore(os.environ.get("SUPABASE_DB_URL", ""))
        try:
            store.ensure_schema()
            value = store.get_document("admin_credentials")
            return value if isinstance(value, dict) else {}
        finally:
            store.close()
    try:
        value = json.loads(CREDENTIALS_FILE.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def save_credentials(payload: dict) -> None:
    if DATA_BACKEND == "postgres":
        from postgres_store import PostgresStore
        store = PostgresStore(os.environ.get("SUPABASE_DB_URL", ""))
        try:
            store.set_document("admin_credentials", payload)
        finally:
            store.close()
        return
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    temporary = CREDENTIALS_FILE.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    os.replace(temporary, CREDENTIALS_FILE)
    try:
        os.chmod(CREDENTIALS_FILE, 0o600)
    except OSError:
        pass


def main() -> int:
    print("=" * 58)
    if DATA_BACKEND == "postgres":
        print("Penyimpanan akun: Supabase PostgreSQL")
    else:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        print(f"Folder data persisten: {DATA_DIR}")
    print("FALN99 — INITIAL OWNER ACCOUNT SETUP")
    print("=" * 58)
    existing = read_existing()
    if existing.get("password_hash"):
        print("Akun admin sudah ada. Menjalankan skrip ini akan menggantinya.")
        answer = input("Lanjutkan reset akun? [y/N]: ").strip().lower()
        if answer not in {"y", "yes"}:
            print("Tidak ada perubahan.")
            return 0

    while True:
        username = input("Nama pengguna admin: ").strip()
        if 3 <= len(username) <= 40 and re.fullmatch(r"[A-Za-z0-9_.-]+", username):
            break
        print("Gunakan 3–40 karakter: huruf, angka, titik, garis bawah, atau tanda hubung.")

    while True:
        password = getpass.getpass("Kata sandi (minimal 14 karakter): ")
        if len(password) < 14:
            print("Kata sandi terlalu pendek. Gunakan minimal 14 karakter.")
            continue
        confirmation = getpass.getpass("Ulangi kata sandi: ")
        if password != confirmation:
            print("Kedua kata sandi tidak sama.")
            continue
        break

    payload = {
        "username": username,
        "password_hash": generate_password_hash(password),
        "hash_method": "Werkzeug password hash",
    }
    save_credentials(payload)
    print("\nAkun pemilik berhasil dibuat.")
    print("Buka /admin/login setelah website dijalankan.")
    print("Simpan kata sandi di pengelola kata sandi; hash tidak dapat digunakan untuk login.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
