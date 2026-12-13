"""Local and S3-compatible private media storage for FALN99.

Audio objects are never served directly. Flask reads a byte range, encrypts it
with the current playback token and returns only the encrypted chunk.
"""
from __future__ import annotations

import mimetypes
import os
import shutil
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, BinaryIO


class MediaStorageError(RuntimeError):
    pass


class MediaStorage:
    def __init__(
        self,
        mode: str,
        music_dir: Path,
        covers_dir: Path,
        supported_audio: set[str],
    ) -> None:
        self.mode = (mode or "local").strip().lower()
        if self.mode not in {"local", "s3"}:
            raise MediaStorageError("MEDIA_STORAGE harus bernilai 'local' atau 's3'.")
        self.music_dir = music_dir
        self.covers_dir = covers_dir
        self.supported_audio = {ext.lower() for ext in supported_audio}
        self._list_cache: tuple[float, list[dict[str, Any]]] | None = None
        self._cache_lock = threading.Lock()
        self._cache_seconds = 8.0
        self.client = None
        self.bucket = ""
        self.audio_prefix = ""
        self.cover_prefix = ""

        if self.mode == "local":
            self.music_dir.mkdir(parents=True, exist_ok=True)
            self.covers_dir.mkdir(parents=True, exist_ok=True)
            return

        endpoint = os.environ.get("S3_ENDPOINT_URL", "").strip()
        self.bucket = os.environ.get("S3_BUCKET", "").strip()
        access_key = os.environ.get("S3_ACCESS_KEY_ID", "").strip()
        secret_key = os.environ.get("S3_SECRET_ACCESS_KEY", "").strip()
        region = os.environ.get("S3_REGION", "auto").strip() or "auto"
        prefix = os.environ.get("S3_KEY_PREFIX", "faln99").strip().strip("/")
        session_token = os.environ.get("S3_SESSION_TOKEN", "").strip()
        if not all((endpoint, self.bucket, access_key, secret_key)):
            raise MediaStorageError(
                "MEDIA_STORAGE=s3 memerlukan S3_ENDPOINT_URL, S3_BUCKET, "
                "S3_ACCESS_KEY_ID, dan S3_SECRET_ACCESS_KEY."
            )
        try:
            import boto3
            from botocore.config import Config

            self.client = boto3.client(
                "s3",
                endpoint_url=endpoint,
                region_name=region,
                aws_access_key_id=access_key,
                aws_secret_access_key=secret_key,
                aws_session_token=session_token or None,
                config=Config(
                    signature_version="s3v4",
                    retries={"max_attempts": 3, "mode": "standard"},
                    connect_timeout=5,
                    read_timeout=25,
                    s3={"addressing_style": os.environ.get("S3_ADDRESSING_STYLE", "auto")},
                ),
            )
        except Exception as exc:  # pragma: no cover - depends on deployment environment
            raise MediaStorageError(f"Gagal menyiapkan koneksi S3-compatible: {exc}") from exc

        self.audio_prefix = f"{prefix}/audio/" if prefix else "audio/"
        self.cover_prefix = f"{prefix}/covers/" if prefix else "covers/"

    @property
    def is_remote(self) -> bool:
        return self.mode == "s3"

    def _audio_key(self, filename: str) -> str:
        safe = Path(filename).name
        if not safe or safe != filename:
            raise ValueError("Nama file audio tidak valid.")
        return self.audio_prefix + safe

    def _cover_key(self, filename: str) -> str:
        safe = Path(filename).name
        if not safe or safe != filename:
            raise ValueError("Nama artwork tidak valid.")
        return self.cover_prefix + safe

    def invalidate_audio_cache(self) -> None:
        with self._cache_lock:
            self._list_cache = None

    def list_audio(self) -> list[dict[str, Any]]:
        """Return filename, size and modified timestamp for supported audio objects."""
        if not self.is_remote:
            self.music_dir.mkdir(parents=True, exist_ok=True)
            result = []
            for path in self.music_dir.iterdir():
                if path.is_file() and path.suffix.lower() in self.supported_audio:
                    try:
                        stat = path.stat()
                        result.append({
                            "filename": path.name,
                            "size": stat.st_size,
                            "modified": int(stat.st_mtime),
                        })
                    except OSError:
                        continue
            return sorted(result, key=lambda item: item["filename"].lower())

        now = datetime.now(timezone.utc).timestamp()
        with self._cache_lock:
            cached = self._list_cache
            if cached and now - cached[0] < self._cache_seconds:
                return [dict(item) for item in cached[1]]

        assert self.client is not None
        paginator = self.client.get_paginator("list_objects_v2")
        result: list[dict[str, Any]] = []
        try:
            for page in paginator.paginate(Bucket=self.bucket, Prefix=self.audio_prefix):
                for obj in page.get("Contents", []):
                    key = str(obj.get("Key") or "")
                    filename = key[len(self.audio_prefix):]
                    if not filename or Path(filename).name != filename:
                        continue
                    if Path(filename).suffix.lower() not in self.supported_audio:
                        continue
                    modified = obj.get("LastModified")
                    modified_ts = int(modified.timestamp()) if modified else 0
                    result.append({
                        "filename": filename,
                        "size": int(obj.get("Size") or 0),
                        "modified": modified_ts,
                    })
        except Exception as exc:
            raise MediaStorageError(f"Gagal membaca daftar audio dari object storage: {exc}") from exc
        result.sort(key=lambda item: item["filename"].lower())
        with self._cache_lock:
            self._list_cache = (now, [dict(item) for item in result])
        return result

    def audio_names(self) -> set[str]:
        return {item["filename"] for item in self.list_audio()}

    def audio_exists(self, filename: str) -> bool:
        return filename in self.audio_names()

    def read_audio_range(self, filename: str, start: int, length: int) -> bytes:
        if start < 0 or length < 1:
            raise ValueError("Rentang audio tidak valid.")
        if not self.is_remote:
            path = self.music_dir / Path(filename).name
            with path.open("rb") as audio_file:
                audio_file.seek(start)
                return audio_file.read(length)

        assert self.client is not None
        end = start + length - 1
        try:
            response = self.client.get_object(
                Bucket=self.bucket,
                Key=self._audio_key(filename),
                Range=f"bytes={start}-{end}",
            )
            body = response["Body"]
            try:
                data = body.read(length + 1)
            finally:
                body.close()
            if len(data) > length:
                data = data[:length]
            return data
        except Exception as exc:
            raise MediaStorageError(f"Gagal membaca potongan audio dari object storage: {exc}") from exc

    def put_audio(self, filename: str, fileobj: BinaryIO, content_type: str | None = None) -> None:
        safe = Path(filename).name
        if safe != filename or not safe:
            raise ValueError("Nama file audio tidak valid.")
        if not self.is_remote:
            destination = self.music_dir / safe
            temporary = destination.with_name(destination.name + ".uploading")
            self.music_dir.mkdir(parents=True, exist_ok=True)
            try:
                with temporary.open("wb") as target:
                    shutil.copyfileobj(fileobj, target, length=1024 * 1024)
                if temporary.stat().st_size <= 0:
                    raise ValueError("File audio kosong.")
                os.replace(temporary, destination)
            finally:
                temporary.unlink(missing_ok=True)
        else:
            assert self.client is not None
            try:
                from boto3.s3.transfer import TransferConfig

                self.client.upload_fileobj(
                    fileobj,
                    self.bucket,
                    self._audio_key(safe),
                    ExtraArgs={"ContentType": content_type or mimetypes.guess_type(safe)[0] or "application/octet-stream"},
                    Config=TransferConfig(
                        multipart_threshold=100 * 1024 * 1024,
                        max_concurrency=1,
                        use_threads=False,
                    ),
                )
            except Exception as exc:
                raise MediaStorageError(f"Gagal mengunggah audio ke object storage: {exc}") from exc
        self.invalidate_audio_cache()

    def delete_audio(self, filename: str) -> None:
        if not self.is_remote:
            (self.music_dir / Path(filename).name).unlink(missing_ok=True)
        else:
            assert self.client is not None
            try:
                self.client.delete_object(Bucket=self.bucket, Key=self._audio_key(filename))
            except Exception as exc:
                raise MediaStorageError(f"Gagal menghapus audio dari object storage: {exc}") from exc
        self.invalidate_audio_cache()

    def put_cover(self, filename: str, data: bytes, content_type: str) -> None:
        if not self.is_remote:
            self.covers_dir.mkdir(parents=True, exist_ok=True)
            (self.covers_dir / Path(filename).name).write_bytes(data)
            return
        assert self.client is not None
        try:
            self.client.put_object(
                Bucket=self.bucket,
                Key=self._cover_key(filename),
                Body=data,
                ContentType=content_type,
                CacheControl="public, max-age=3600",
            )
        except Exception as exc:
            raise MediaStorageError(f"Gagal mengunggah artwork ke object storage: {exc}") from exc

    def cover_exists(self, filename: str) -> bool:
        safe = Path(filename).name
        if not safe or safe != filename:
            return False
        if not self.is_remote:
            return (self.covers_dir / safe).is_file()
        assert self.client is not None
        try:
            self.client.head_object(Bucket=self.bucket, Key=self._cover_key(safe))
            return True
        except Exception as exc:
            response = getattr(exc, "response", {})
            status = response.get("ResponseMetadata", {}).get("HTTPStatusCode")
            code = response.get("Error", {}).get("Code")
            if status == 404 or code in {"404", "NoSuchKey", "NotFound"}:
                return False
            raise MediaStorageError(f"Gagal memeriksa artwork di object storage: {exc}") from exc

    def read_cover(self, filename: str) -> tuple[bytes, str]:
        safe = Path(filename).name
        if not safe or safe != filename:
            raise FileNotFoundError("Artwork tidak ditemukan.")
        if not self.is_remote:
            path = self.covers_dir / safe
            data = path.read_bytes()
            content_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
            return data, content_type
        assert self.client is not None
        try:
            response = self.client.get_object(Bucket=self.bucket, Key=self._cover_key(safe))
            body = response["Body"]
            try:
                data = body.read()
            finally:
                body.close()
            content_type = response.get("ContentType") or mimetypes.guess_type(safe)[0] or "application/octet-stream"
            return data, content_type
        except Exception as exc:
            response = getattr(exc, "response", {})
            code = response.get("Error", {}).get("Code")
            if code in {"404", "NoSuchKey", "NotFound"}:
                raise FileNotFoundError("Artwork tidak ditemukan.") from exc
            raise MediaStorageError(f"Gagal membaca artwork dari object storage: {exc}") from exc
