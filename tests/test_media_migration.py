from __future__ import annotations

import json
import tempfile
import unittest
import sys
import types
from pathlib import Path
from unittest.mock import patch

import migrate_media_to_s3 as migration


class FakeBody:
    def __init__(self, data: bytes):
        self.data = data
        self.offset = 0
        self.closed = False

    def read(self, size: int = -1) -> bytes:
        if size < 0:
            size = len(self.data) - self.offset
        out = self.data[self.offset:self.offset + size]
        self.offset += len(out)
        return out

    def close(self):
        self.closed = True


class FakeS3:
    def __init__(self):
        self.objects = {}

    def head_object(self, Bucket, Key):
        if Key not in self.objects:
            exc = RuntimeError("not found")
            exc.response = {"Error": {"Code": "NoSuchKey"}, "ResponseMetadata": {"HTTPStatusCode": 404}}
            raise exc
        data, extra = self.objects[Key]
        return {"ContentLength": len(data), **extra}

    def get_object(self, Bucket, Key):
        data, extra = self.objects[Key]
        return {"Body": FakeBody(data), "ContentLength": len(data), **extra}

    def upload_file(self, Filename, Bucket, Key, ExtraArgs=None, Config=None):
        data = Path(Filename).read_bytes()
        self.objects[Key] = (data, {"Metadata": (ExtraArgs or {}).get("Metadata", {})})


class MediaMigrationTests(unittest.TestCase):
    def make_source(self, root: Path):
        (root / "music").mkdir(parents=True)
        (root / "static" / "covers").mkdir(parents=True)
        (root / "static" / "images").mkdir(parents=True)
        (root / "music" / "one.mp3").write_bytes(b"audio-one")
        (root / "music" / "two.mp3").write_bytes(b"audio-two")
        (root / "music" / "not-listed.mp3").write_bytes(b"orphan")
        (root / "music" / "LETakkan_LAGU_DI_SINI.txt").write_text("placeholder", encoding="utf-8")
        (root / "static" / "covers" / "cover.webp").write_bytes(b"cover")
        (root / "library.json").write_text(json.dumps({
            "tracks": {
                "one.mp3": {"title": "One", "cover": "static/covers/cover.webp"},
                "two.mp3": {"title": "Two", "cover": ""},
            },
            "releases": [{"title": "EP", "cover": "cover.webp", "track_files": ["one.mp3", "two.mp3"]}],
            "collections": [],
        }), encoding="utf-8")

    def test_inventory_marks_orphans_and_track_refs(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            self.make_source(root)
            audio, covers, orphan, missing, warnings = migration.inventory_media(root, "faln99")
            self.assertEqual({x.filename for x in audio if x.referenced_by_catalog}, {"one.mp3", "two.mp3"})
            self.assertEqual(orphan, ["not-listed.mp3"])
            self.assertEqual(missing, [])
            self.assertNotIn("LETakkan_LAGU_DI_SINI.txt", {x.filename for x in audio})
            self.assertEqual({x.filename for x in covers}, {"cover.webp"})
            self.assertEqual(warnings, [])

    def test_inventory_reports_missing_audio_and_cover(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            self.make_source(root)
            payload = json.loads((root / "library.json").read_text(encoding="utf-8"))
            payload["tracks"]["gone.mp3"] = {"cover": "missing.png"}
            (root / "library.json").write_text(json.dumps(payload), encoding="utf-8")
            _audio, _covers, _orphan, missing, warnings = migration.inventory_media(root, "faln99")
            self.assertEqual(missing, ["gone.mp3"])
            self.assertEqual(warnings, ["missing.png"])

    def test_remote_object_detected_as_missing_or_identical(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "one.mp3"
            path.write_bytes(b"audio-one")
            item = migration.MediaItem("audio", path.name, str(path), "faln99/audio/one.mp3", path.stat().st_size, migration.sha256_file(path))
            client = FakeS3()
            self.assertEqual(migration.existing_object_state(client, "bucket", item), "MISSING")
            client.objects[item.key] = (b"audio-one", {})
            self.assertEqual(migration.existing_object_state(client, "bucket", item), "IDENTICAL")
            client.objects[item.key] = (b"different", {})
            self.assertTrue(migration.existing_object_state(client, "bucket", item).startswith("CONFLICT"))

    def test_remote_sha256_reads_stream_in_chunks(self):
        client = FakeS3()
        client.objects["key"] = (b"123456789", {})
        size, digest = migration.remote_sha256(client, "bucket", "key")
        self.assertEqual(size, 9)
        self.assertEqual(digest, migration.hashlib.sha256(b"123456789").hexdigest())


    def test_explicit_dry_run_argument_is_supported(self):
        args = migration.build_arg_parser().parse_args([
            "--source-data", "C:/FALN99", "--dry-run"
        ])
        self.assertTrue(args.dry_run)
        self.assertFalse(args.execute)

    def test_execute_and_dry_run_cannot_be_combined(self):
        from contextlib import redirect_stderr
        from io import StringIO

        with redirect_stderr(StringIO()):
            with self.assertRaises(SystemExit) as raised:
                migration.build_arg_parser().parse_args([
                    "--source-data", "C:/FALN99", "--dry-run", "--execute"
                ])
        self.assertEqual(raised.exception.code, 2)

    def test_upload_and_verify_checks_size_and_sha256(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "track.mp3"
            path.write_bytes(b"sample-mp3-data")
            item = migration.MediaItem("audio", path.name, str(path), "faln99/audio/track.mp3", path.stat().st_size, migration.sha256_file(path))
            fake_boto3 = types.ModuleType("boto3")
            fake_s3 = types.ModuleType("boto3.s3")
            fake_transfer = types.ModuleType("boto3.s3.transfer")
            class FakeTransferConfig:
                def __init__(self, **kwargs):
                    self.kwargs = kwargs
            fake_transfer.TransferConfig = FakeTransferConfig
            fake_s3.transfer = fake_transfer
            fake_boto3.s3 = fake_s3
            with patch.dict(sys.modules, {"boto3": fake_boto3, "boto3.s3": fake_s3, "boto3.s3.transfer": fake_transfer}):
                client = FakeS3()
                migration.upload_and_verify(client, "bucket", item)
                self.assertEqual(client.objects[item.key][0], b"sample-mp3-data")


if __name__ == "__main__":
    unittest.main()
