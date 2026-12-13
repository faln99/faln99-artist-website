from __future__ import annotations

import os
import secrets
import sys
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")


def main() -> int:
    endpoint = os.environ.get("S3_ENDPOINT_URL", "").strip()
    bucket = os.environ.get("S3_BUCKET", "").strip()
    access = os.environ.get("S3_ACCESS_KEY_ID", "").strip()
    secret = os.environ.get("S3_SECRET_ACCESS_KEY", "").strip()
    region = os.environ.get("S3_REGION", "ap-southeast-1").strip()
    prefix = os.environ.get("S3_KEY_PREFIX", "faln99").strip().strip("/")
    if not all((endpoint, bucket, access, secret)):
        print("ERROR: Lengkapi variabel S3 di .env terlebih dahulu.")
        return 2

    try:
        import boto3
        from botocore.config import Config
    except ImportError:
        print("ERROR: boto3 belum terpasang. Jalankan pip install -r requirements-cloud.txt")
        return 2

    client = boto3.client(
        "s3",
        endpoint_url=endpoint,
        region_name=region,
        aws_access_key_id=access,
        aws_secret_access_key=secret,
        config=Config(
            signature_version="s3v4",
            retries={"max_attempts": 2, "mode": "standard"},
            connect_timeout=5,
            read_timeout=15,
            s3={"addressing_style": os.environ.get("S3_ADDRESSING_STYLE", "path")},
        ),
    )

    # Deterministic multi-megabyte object lets us check that the server honors byte ranges.
    payload = bytes((index * 37 + 11) % 256 for index in range(2 * 1024 * 1024))
    test_name = f"faln99-range-{secrets.token_hex(8)}.bin"
    key_prefix = f"{prefix}/audio/_connection_test/" if prefix else "audio/_connection_test/"
    key = key_prefix + test_name
    ranges = [(128_000, 32_768), (900_000, 65_536), (1_900_000, 40_000)]
    created = False
    try:
        print("[1/3] Mengunggah objek rentang percobaan...")
        client.put_object(Bucket=bucket, Key=key, Body=payload, ContentType="application/octet-stream")
        created = True
        print("      LULUS — objek percobaan tersedia.")

        print("[2/3] Menguji permintaan byte-range...")
        for index, (start, length) in enumerate(ranges, start=1):
            end = start + length - 1
            response = client.get_object(Bucket=bucket, Key=key, Range=f"bytes={start}-{end}")
            body = response["Body"]
            try:
                actual = body.read()
            finally:
                body.close()
            expected = payload[start:start + length]
            content_range = response.get("ContentRange", "")
            if actual != expected:
                raise RuntimeError(f"Range #{index} mengembalikan isi/ukuran yang tidak sesuai.")
            if content_range and not content_range.startswith(f"bytes {start}-{end}/"):
                raise RuntimeError(f"Content-Range #{index} tidak sesuai: {content_range}")
            print(f"      LULUS — range #{index} ({start}-{end}) cocok.")

        print("[3/3] Menghapus objek rentang percobaan...")
        client.delete_object(Bucket=bucket, Key=key)
        created = False
        print("      LULUS — objek percobaan dihapus.")
        print("\nHASIL: BYTE-RANGE GET BERFUNGSI.")
        print("Supabase Storage siap diuji dengan mekanisme streaming potongan FALN99.")
        return 0
    except Exception as exc:
        print(f"\nGAGAL — {exc}")
        return 1
    finally:
        if created:
            try:
                client.delete_object(Bucket=bucket, Key=key)
            except Exception:
                print("PERINGATAN: objek percobaan mungkin tertinggal pada prefix _connection_test.")


if __name__ == "__main__":
    raise SystemExit(main())
