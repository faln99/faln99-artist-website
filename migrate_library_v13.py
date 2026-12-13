from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
LIBRARY = ROOT / "library.json"
BACKUP = ROOT / "library.legacy.backup.json"
STRUCTURED_KEYS = {"tracks", "releases", "collections"}


def main() -> int:
    if not LIBRARY.is_file():
        print("library.json tidak ditemukan. Jalankan skrip ini dari folder proyek FALN99.")
        return 1

    try:
        data = json.loads(LIBRARY.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"library.json tidak dapat dibaca: {exc}")
        return 1

    if not isinstance(data, dict):
        print("Format library.json tidak sesuai: isi file harus berupa objek JSON.")
        return 1

    if STRUCTURED_KEYS.intersection(data):
        print("library.json sudah menggunakan format terstruktur v1.3. Tidak ada perubahan.")
        return 0

    if BACKUP.exists():
        print("library.legacy.backup.json sudah ada. Skrip dihentikan agar cadangan lama tidak tertimpa.")
        print("Pindahkan atau ganti nama file cadangan tersebut secara manual sebelum mencoba lagi.")
        return 1

    try:
        # Create a byte-for-byte backup before changing the live metadata file.
        BACKUP.write_bytes(LIBRARY.read_bytes())
        converted = {"tracks": data, "releases": [], "collections": []}
        LIBRARY.write_text(json.dumps(converted, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    except OSError as exc:
        print(f"Migrasi gagal: {exc}")
        return 1

    print("Migrasi selesai.")
    print("- Metadata lama sekarang berada di bagian 'tracks'.")
    print("- Format 'releases' dan 'collections' sudah disiapkan.")
    print("- Cadangan asli tersimpan sebagai library.legacy.backup.json.")
    print("- Lagu dengan album lama selain 'Single' tetap dikelompokkan otomatis.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
