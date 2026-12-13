from __future__ import annotations

import io
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from media_storage import MediaStorage


class FakeBody:
    def __init__(self, data: bytes):
        self._stream = io.BytesIO(data)

    def read(self, size: int = -1) -> bytes:
        return self._stream.read(size)

    def close(self) -> None:
        self._stream.close()


class FakePaginator:
    def __init__(self, objects):
        self.objects = objects

    def paginate(self, **_kwargs):
        yield {"Contents": [
            {"Key": key, "Size": len(value[0]), "LastModified": value[2]}
            for key, value in self.objects.items()
        ]}


class FakeS3:
    def __init__(self):
        self.objects = {}

    def get_paginator(self, _name):
        return FakePaginator(self.objects)

    def upload_fileobj(self, fileobj, bucket, key, ExtraArgs=None, Config=None):
        self.objects[key] = (fileobj.read(), (ExtraArgs or {}).get("ContentType", "application/octet-stream"), datetime.now(timezone.utc))

    def put_object(self, Bucket, Key, Body, ContentType, **_kwargs):
        self.objects[Key] = (Body if isinstance(Body, bytes) else Body.read(), ContentType, datetime.now(timezone.utc))

    def get_object(self, Bucket, Key, Range=None):
        data, content_type, modified = self.objects[Key]
        if Range:
            bounds = Range.removeprefix("bytes=").split("-")
            data = data[int(bounds[0]):int(bounds[1]) + 1]
        return {"Body": FakeBody(data), "ContentType": content_type}

    def delete_object(self, Bucket, Key):
        self.objects.pop(Key, None)

    def head_object(self, Bucket, Key):
        data, content_type, modified = self.objects[Key]
        return {"ContentLength": len(data), "ContentType": content_type}


class MediaStorageTests(unittest.TestCase):
    def test_local_audio_and_cover_lifecycle(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            store = MediaStorage("local", root / "music", root / "covers", {".mp3", ".wav"})
            store.put_audio("song.mp3", io.BytesIO(b"0123456789"), "audio/mpeg")
            self.assertEqual(store.audio_names(), {"song.mp3"})
            self.assertEqual(store.read_audio_range("song.mp3", 3, 4), b"3456")
            store.put_cover("cover.webp", b"RIFFxxxxWEBPdata", "image/webp")
            self.assertTrue(store.cover_exists("cover.webp"))
            data, content_type = store.read_cover("cover.webp")
            self.assertEqual(data, b"RIFFxxxxWEBPdata")
            self.assertEqual(content_type, "image/webp")
            store.delete_audio("song.mp3")
            self.assertEqual(store.audio_names(), set())

    def test_s3_compatible_adapter(self):
        store = MediaStorage.__new__(MediaStorage)
        store.mode = "s3"
        store.music_dir = Path("unused")
        store.covers_dir = Path("unused")
        store.supported_audio = {".mp3", ".wav"}
        store.client = FakeS3()
        store.bucket = "private-bucket"
        store.audio_prefix = "faln99/audio/"
        store.cover_prefix = "faln99/covers/"
        store._list_cache = None
        import threading
        store._cache_lock = threading.Lock()
        store._cache_seconds = 8.0

        store.put_audio("song.mp3", io.BytesIO(b"abcdefghij"), "audio/mpeg")
        self.assertEqual(store.audio_names(), {"song.mp3"})
        self.assertEqual(store.read_audio_range("song.mp3", 2, 5), b"cdefg")
        store.put_cover("cover.png", b"\x89PNG\r\n\x1a\nart", "image/png")
        self.assertTrue(store.cover_exists("cover.png"))
        data, mime = store.read_cover("cover.png")
        self.assertEqual(data, b"\x89PNG\r\n\x1a\nart")
        self.assertEqual(mime, "image/png")
        store.delete_audio("song.mp3")
        self.assertEqual(store.audio_names(), set())


if __name__ == "__main__":
    unittest.main()
