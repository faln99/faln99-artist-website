from __future__ import annotations

import atexit
import base64
import hashlib
import hmac
import json
import math
import mimetypes
import os
import re
import tempfile
import secrets
import sqlite3
import threading
import queue
import time
from pathlib import Path
from datetime import date, datetime, timedelta, timezone
from typing import Any
from urllib.parse import urlparse

from flask import Flask, abort, jsonify, make_response, redirect, render_template, request, session, url_for
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from dotenv import load_dotenv
from werkzeug.utils import secure_filename
from werkzeug.security import check_password_hash
from werkzeug.middleware.proxy_fix import ProxyFix

from media_storage import MediaStorage, MediaStorageError
from postgres_store import PostgresStore, PostgresStoreError

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")
# On cloud hosts, point this to a persistent mounted volume (for example /data).
# Keeping it unset preserves the existing Windows/local folder layout.
DATA_DIR = Path(os.environ.get("FALN99_DATA_DIR", "").strip() or str(BASE_DIR)).expanduser().resolve()
MUSIC_DIR = DATA_DIR / "music"
COVERS_DIR = DATA_DIR / "static" / "covers"
CONFIG_FILE = DATA_DIR / "site.json"
LIBRARY_FILE = DATA_DIR / "library.json"
SUPPORTED_AUDIO = {".mp3", ".wav", ".ogg", ".oga", ".m4a", ".aac", ".flac", ".webm"}
MEDIA_STORAGE_MODE = os.environ.get("MEDIA_STORAGE", "local").strip().lower()
MEDIA_STORE = MediaStorage(MEDIA_STORAGE_MODE, MUSIC_DIR, COVERS_DIR, SUPPORTED_AUDIO)
DATA_BACKEND = os.environ.get("DATA_BACKEND", "local").strip().lower()
if DATA_BACKEND not in {"local", "postgres"}:
    raise RuntimeError("DATA_BACKEND harus bernilai 'local' atau 'postgres'.")
POSTGRES_STORE = None
if DATA_BACKEND == "postgres":
    POSTGRES_STORE = PostgresStore(os.environ.get("SUPABASE_DB_URL", ""))
CHUNK_SIZE = 256 * 1024
TOKEN_MAX_AGE = 15 * 60
ADMIN_CREDENTIALS_FILE = DATA_DIR / ".admin_credentials.json"
ANALYTICS_DB = DATA_DIR / "analytics.sqlite3"
ANALYTICS_RETENTION_DAYS = 730
APP_UTC_OFFSET_HOURS = int(os.environ.get("FALN99_UTC_OFFSET_HOURS", "7"))
APP_TIMEZONE = timezone(timedelta(hours=APP_UTC_OFFSET_HOURS))
ANALYTICS_QUEUE_LIMIT = 5000
ADMIN_SESSION_SECONDS = 2 * 60 * 60
ADMIN_LOGIN_WINDOW = 15 * 60
ADMIN_MAX_ATTEMPTS = 5
DEFAULT_AUDIO_UPLOAD = 48_000_000 if MEDIA_STORAGE_MODE == "s3" else 500 * 1024 * 1024
MAX_AUDIO_UPLOAD = int(os.environ.get("FALN99_MAX_AUDIO_UPLOAD", str(DEFAULT_AUDIO_UPLOAD)))
MAX_COVER_UPLOAD = 10 * 1024 * 1024
_LOGIN_ATTEMPTS: dict[str, list[float]] = {}
_ANALYTICS_QUEUE: queue.Queue = queue.Queue(maxsize=ANALYTICS_QUEUE_LIMIT)
_ANALYTICS_WORKER: threading.Thread | None = None
_ANALYTICS_INIT_LOCK = threading.Lock()
_ANALYTICS_WORKER_LOCK = threading.Lock()
_ANALYTICS_SCHEMA_READY = False
_ANALYTICS_STOPPING = False
_ANALYTICS_DROPPED = 0
_ANALYTICS_RATE: dict[str, list[float]] = {}
_ANALYTICS_LAST_CLEANUP = 0.0


def app_today() -> date:
    """Return the artist's reporting date (UTC+7 by default for Indonesia)."""
    return datetime.now(APP_TIMEZONE).date()


def _init_analytics_db() -> None:
    """Prepare daily aggregate storage without recording visitor identifiers."""
    global _ANALYTICS_SCHEMA_READY
    if _ANALYTICS_SCHEMA_READY:
        return
    with _ANALYTICS_INIT_LOCK:
        if _ANALYTICS_SCHEMA_READY:
            return
        if DATA_BACKEND == "postgres":
            assert POSTGRES_STORE is not None
            POSTGRES_STORE.ensure_schema()
        else:
            ANALYTICS_DB.parent.mkdir(parents=True, exist_ok=True)
            with sqlite3.connect(ANALYTICS_DB, timeout=8) as conn:
                conn.execute("PRAGMA busy_timeout=8000")
                try:
                    conn.execute("PRAGMA journal_mode=WAL")
                except sqlite3.OperationalError:
                    pass
                conn.execute("""
                    CREATE TABLE IF NOT EXISTS analytics_daily (
                        day TEXT NOT NULL,
                        event_type TEXT NOT NULL,
                        item_id TEXT NOT NULL DEFAULT '',
                        label TEXT NOT NULL DEFAULT '',
                        count INTEGER NOT NULL DEFAULT 0,
                        PRIMARY KEY (day, event_type, item_id, label)
                    )
                """)
                conn.execute("CREATE INDEX IF NOT EXISTS idx_analytics_daily_day ON analytics_daily(day)")
        _ANALYTICS_SCHEMA_READY = True


def _persist_analytics_batch(batch: list[tuple[str, str, str, str]]) -> None:
    global _ANALYTICS_LAST_CLEANUP
    if not batch:
        return
    _init_analytics_db()
    if DATA_BACKEND == "postgres":
        assert POSTGRES_STORE is not None
        now = time.time()
        cutoff = None
        if now - _ANALYTICS_LAST_CLEANUP > 24 * 60 * 60:
            cutoff = (app_today() - timedelta(days=ANALYTICS_RETENTION_DAYS)).isoformat()
        POSTGRES_STORE.persist_analytics_batch(batch, cutoff)
        if cutoff:
            _ANALYTICS_LAST_CLEANUP = now
        return
    with sqlite3.connect(ANALYTICS_DB, timeout=8) as conn:
        conn.execute("PRAGMA busy_timeout=8000")
        conn.executemany("""
            INSERT INTO analytics_daily(day, event_type, item_id, label, count)
            VALUES (?, ?, ?, ?, 1)
            ON CONFLICT(day, event_type, item_id, label)
            DO UPDATE SET count = count + 1
        """, batch)
        now = time.time()
        if now - _ANALYTICS_LAST_CLEANUP > 24 * 60 * 60:
            cutoff = (app_today() - timedelta(days=ANALYTICS_RETENTION_DAYS)).isoformat()
            conn.execute("DELETE FROM analytics_daily WHERE day < ?", (cutoff,))
            _ANALYTICS_LAST_CLEANUP = now


def _analytics_worker_loop() -> None:
    while True:
        try:
            first = _ANALYTICS_QUEUE.get(timeout=2.0)
        except queue.Empty:
            if _ANALYTICS_STOPPING:
                break
            continue
        if first is None:
            _ANALYTICS_QUEUE.task_done()
            break
        batch = [first]
        stop_after_batch = False
        while len(batch) < 100:
            try:
                item = _ANALYTICS_QUEUE.get_nowait()
            except queue.Empty:
                break
            if item is None:
                _ANALYTICS_QUEUE.task_done()
                stop_after_batch = True
                break
            batch.append(item)
        try:
            _persist_analytics_batch(batch)
        except Exception:
            # Analytics must never interrupt or slow the playback request path.
            # This includes transient PostgreSQL/Supabase connection errors.
            app.logger.warning("FALN99 analytics batch was dropped after a storage error.", exc_info=True)
        finally:
            for _ in batch:
                _ANALYTICS_QUEUE.task_done()
        if stop_after_batch:
            break


def _ensure_analytics_worker() -> None:
    global _ANALYTICS_WORKER
    _init_analytics_db()
    with _ANALYTICS_WORKER_LOCK:
        if _ANALYTICS_WORKER is None or not _ANALYTICS_WORKER.is_alive():
            _ANALYTICS_WORKER = threading.Thread(
                target=_analytics_worker_loop,
                name="faln99-analytics-writer",
                daemon=True,
            )
            _ANALYTICS_WORKER.start()


def _enqueue_analytics(event_type: str, item_id: str = "", label: str = "") -> bool:
    global _ANALYTICS_DROPPED
    try:
        _ensure_analytics_worker()
        record = (app_today().isoformat(), event_type, item_id, label)
        _ANALYTICS_QUEUE.put_nowait(record)
        return True
    except queue.Full:
        _ANALYTICS_DROPPED += 1
        return False
    except Exception:
        return False


def _stop_analytics_worker() -> None:
    global _ANALYTICS_STOPPING
    _ANALYTICS_STOPPING = True
    worker = _ANALYTICS_WORKER
    if worker and worker.is_alive():
        try:
            _ANALYTICS_QUEUE.put(None, timeout=1.0)
        except queue.Full:
            pass
        worker.join(timeout=3.0)


atexit.register(_stop_analytics_worker)

def get_secret_key() -> str:
    configured = os.environ.get("SUNO_ARTIST_SECRET", "").strip()
    if configured:
        return configured
    if DATA_BACKEND == "postgres" and os.environ.get("DEPLOYMENT_ENV", "").lower() == "production":
        raise RuntimeError(
            "SUNO_ARTIST_SECRET wajib diatur pada deployment PostgreSQL produksi; jangan membuat secret pada disk sementara."
        )
    # Keep a per-install key across restarts without shipping a shared default.
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    key_file = DATA_DIR / ".secret_key"
    try:
        if key_file.is_file():
            saved = key_file.read_text(encoding="utf-8").strip()
            if saved:
                return saved
        generated = secrets.token_hex(48)
        key_file.write_text(generated, encoding="utf-8")
        try:
            os.chmod(key_file, 0o600)
        except OSError:
            pass
        return generated
    except OSError as exc:
        if os.environ.get("DEPLOYMENT_ENV", "").lower() == "production":
            raise RuntimeError(
                "Secret key tidak dapat disimpan. Atur SUNO_ARTIST_SECRET atau pasang FALN99_DATA_DIR yang persisten."
            ) from exc
        # Local development fallback only. Production must use a persistent key.
        return secrets.token_hex(48)


app = Flask(__name__, static_folder="static", template_folder="templates")
app.config.update(
    SECRET_KEY=get_secret_key(),
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=os.environ.get("COOKIE_SECURE", "false").lower() == "true",
    MAX_CONTENT_LENGTH=MAX_AUDIO_UPLOAD + MAX_COVER_UPLOAD + 2 * 1024 * 1024,
)

# Most container platforms terminate HTTPS at one trusted reverse proxy.
# Disable this if the app is exposed directly or sits behind a different topology.
if os.environ.get("USE_PROXY_FIX", "false").lower() == "true":
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)


def _postgres_document_key(path: Path) -> str | None:
    return {
        "site.json": "site",
        "library.json": "library",
        ".admin_credentials.json": "admin_credentials",
    }.get(Path(path).name)


def load_json(path: Path, fallback: Any) -> Any:
    if DATA_BACKEND == "postgres":
        key = _postgres_document_key(path)
        if key:
            assert POSTGRES_STORE is not None
            value = POSTGRES_STORE.get_document(key)
            return fallback if value is None else value
    try:
        with path.open("r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, json.JSONDecodeError):
        return fallback


def slugify(value: str) -> str:
    value = value.lower().strip()
    value = re.sub(r"[^a-z0-9]+", "-", value)
    return value.strip("-") or "track"


def get_site_config() -> dict[str, Any]:
    defaults = {
        "artist_name": "FALN99",
        "tagline": "Menelusuri sisi gelap manusia melalui suara.",
        "hero_title": "THE DARK",
        "hero_title_em": "WITHIN US.",
        "hero_kicker": "INDEPENDENT SUNO MUSIC PROJECT · INDONESIA",
        "library_description": "Horor menjadi wilayah utama. Rock, metal, blues, dan eksplorasi lain hadir sebagai bahasa berbeda untuk menceritakan manusia.",
        "bio": "FALN99 adalah proyek musik independen yang bergerak terutama di wilayah horor, lalu menjelajah rock, metal, blues, dan sejumlah warna lain.",
        "location": "INDEPENDENT SUNO MUSIC PROJECT · INDONESIA",
        "footer_note": "Genre berubah. Bayangan manusia tetap tinggal.",
        "accent": "#bd493f",
        "social_links": [],
    }
    data = load_json(CONFIG_FILE, {})
    if not isinstance(data, dict):
        data = {}
    defaults.update({k: v for k, v in data.items() if k in defaults})
    if not isinstance(defaults.get("social_links"), list):
        defaults["social_links"] = []
    return defaults


def load_library_data() -> tuple[dict[str, Any], dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
    """Read both the legacy flat library and the structured v1.3 format."""
    raw = load_json(LIBRARY_FILE, {})
    if not isinstance(raw, dict):
        raw = {}

    structured = any(key in raw for key in ("tracks", "releases", "collections"))
    if structured:
        track_meta = raw.get("tracks", {})
        releases = raw.get("releases", [])
        collections = raw.get("collections", [])
    else:
        track_meta = raw
        releases = []
        collections = []

    if not isinstance(track_meta, dict):
        track_meta = {}
    if not isinstance(releases, list):
        releases = []
    if not isinstance(collections, list):
        collections = []
    return raw, track_meta, releases, collections


def safe_cover(value: Any) -> str:
    # Older catalog versions may store a relative path such as
    # "static/covers/cover.webp"; keep accepting its basename during migration.
    raw_value = str(value or "").replace("\\", "/")
    filename = Path(raw_value).name
    if filename and filename not in {".", ".."} and "\x00" not in filename:
        if MEDIA_STORE.is_remote or (COVERS_DIR / filename).is_file():
            return f"/media/covers/{filename}"
    return "/static/images/faln99-master-artwork.webp"


def scan_tracks(metadata: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """List local or object-storage audio without exposing storage keys publicly."""
    if metadata is None:
        _raw, metadata, _releases, _collections = load_library_data()
    default_artist = get_site_config()["artist_name"]
    tracks: list[dict[str, Any]] = []

    for media in MEDIA_STORE.list_audio():
        filename = media["filename"]
        stem = Path(filename).stem
        meta = metadata.get(filename, {})
        if not isinstance(meta, dict):
            meta = {}
        digest = hashlib.sha256(filename.encode("utf-8")).hexdigest()[:7]
        track_id = f"{slugify(stem)}-{digest}"
        themes = clean_themes(meta.get("themes", []))
        moods = clean_themes(meta.get("moods", []))
        hidden_gem_value = meta.get("hidden_gem", False)
        tracks.append({
            "id": track_id,
            "filename": filename,
            "title": str(meta.get("title") or stem),
            "artist": str(meta.get("artist") or default_artist),
            "album": str(meta.get("album") or "Single"),
            "year": str(meta.get("year") or ""),
            "genre": str(meta.get("genre") or "Other"),
            "description": str(meta.get("description") or ""),
            "story": str(meta.get("story") or ""),
            "credits": str(meta.get("credits") or ""),
            "themes": themes,
            "moods": moods,
            "track_number": meta.get("track_number", ""),
            "featured": meta.get("featured", False) is True or str(meta.get("featured", "")).strip().lower() in {"1", "true", "yes", "on"},
            "hidden_gem": hidden_gem_value is True or str(hidden_gem_value).strip().lower() in {"1", "true", "yes", "on"},
            "added_at": int(media.get("modified") or 0),
            "release_id": str(meta.get("release_id") or ""),
            "cover": safe_cover(meta.get("cover")),
            "size": int(media.get("size") or 0),
            "_storage_name": filename,
        })

    return tracks


def get_full_catalog() -> dict[str, Any]:
    """Build public track/release/collection objects without exposing audio paths."""
    _raw, metadata, release_config, collection_config = load_library_data()
    tracks = scan_tracks(metadata)
    by_filename = {track["filename"]: track for track in tracks}
    releases: list[dict[str, Any]] = []
    release_by_id: dict[str, dict[str, Any]] = {}

    # First register explicitly configured releases.
    for item in release_config:
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or "Untitled Release").strip()
        release_id = slugify(str(item.get("id") or title))
        release_type = str(item.get("type") or "album").lower()
        if release_type not in {"album", "ep", "single", "compilation"}:
            release_type = "album"
        release = {
            "id": release_id,
            "slug": slugify(str(item.get("slug") or release_id)),
            "title": title,
            "type": release_type,
            "year": str(item.get("year") or ""),
            "description": str(item.get("description") or ""),
            "theme": str(item.get("theme") or ""),
            "cover": safe_cover(item.get("cover")),
            "track_files": [str(name) for name in item.get("track_files", [])] if isinstance(item.get("track_files", []), list) else [],
            "tracks": [],
        }
        releases.append(release)
        release_by_id[release_id] = release

    # Match tracks to explicit releases using either release_id or track_files.
    for release in releases:
        for filename in release["track_files"]:
            track = by_filename.get(filename)
            if track and track["release_id"] not in release_by_id:
                track["release_id"] = release["id"]
    for track in tracks:
        if track["release_id"] not in release_by_id:
            track["release_id"] = ""

    # Backward compatibility: infer an album from the existing `album` field;
    # tracks still marked Single become individual single releases.
    inferred: dict[str, dict[str, Any]] = {}
    for track in tracks:
        if track["release_id"]:
            continue
        album_name = track["album"].strip()
        if album_name and album_name.lower() != "single":
            key = "legacy-" + slugify(album_name)
            if key not in inferred:
                inferred[key] = {
                    "id": key, "slug": slugify(album_name), "title": album_name,
                    "type": "album", "year": track["year"],
                    "description": "", "theme": "", "cover": "/static/images/faln99-master-artwork.webp",
                    "track_files": [], "tracks": [],
                }
            track["release_id"] = key
        else:
            key = "single-" + track["id"]
            inferred[key] = {
                "id": key, "slug": f"{slugify(track['title'])}-{track['id'].rsplit('-', 1)[-1]}", "title": track["title"],
                "type": "single", "year": track["year"],
                "description": track["description"], "theme": "", "cover": track["cover"],
                "track_files": [], "tracks": [],
            }
            track["release_id"] = key
    for release in inferred.values():
        releases.append(release)
        release_by_id[release["id"]] = release

    # Populate release track lists and apply release artwork as the track fallback.
    for track in tracks:
        release = release_by_id.get(track["release_id"])
        if release:
            release["tracks"].append(track["id"])
            if not track["year"] and release["year"]:
                track["year"] = release["year"]
            track["album"] = release["title"]
            if track["cover"] == "/static/images/faln99-master-artwork.webp" and release["cover"] != "/static/images/faln99-master-artwork.webp":
                track["cover"] = release["cover"]

    # Preserve the configured track_files order; otherwise sort by track_number,
    # then title, so an album's tracklist is deterministic.
    track_by_id_for_order = {track["id"]: track for track in tracks}
    for release in releases:
        manual_order = {filename: index for index, filename in enumerate(release.get("track_files", []))}
        def release_track_key(track_id: str):
            track = track_by_id_for_order[track_id]
            if track["filename"] in manual_order:
                return (0, manual_order[track["filename"]], track["title"].lower())
            try:
                number = int(track["track_number"])
            except (TypeError, ValueError):
                number = 9999
            return (1, number, track["title"].lower())
        release["tracks"].sort(key=release_track_key)

    # Empty, planned releases are omitted from the public catalogue.
    releases = [release for release in releases if release["tracks"]]
    for release in releases:
        release["track_count"] = len(release["tracks"])
        release["genres"] = sorted({track["genre"] for track in tracks if track["id"] in release["tracks"]})
        release["href"] = f"/release/{release['slug']}"

    track_by_id = {track["id"]: track for track in tracks}
    collections: list[dict[str, Any]] = []
    for item in collection_config:
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or "Untitled Collection").strip()
        collection_id = slugify(str(item.get("id") or title))
        filenames = item.get("track_files", [])
        if not isinstance(filenames, list):
            filenames = []
        member_ids = [by_filename[name]["id"] for name in filenames if name in by_filename]
        # Also accept track IDs for easier curation after the site has generated them.
        for value in item.get("track_ids", []) if isinstance(item.get("track_ids", []), list) else []:
            if value in track_by_id and value not in member_ids:
                member_ids.append(value)
        member_ids = [track_id for track_id in member_ids if track_id in track_by_id]
        if not member_ids:
            continue
        collections.append({
            "id": collection_id,
            "slug": slugify(str(item.get("slug") or collection_id)),
            "title": title,
            "theme": str(item.get("theme") or "CURATED COLLECTION"),
            "description": str(item.get("description") or ""),
            "cover": safe_cover(item.get("cover")),
            "tracks": member_ids,
            "track_count": len(member_ids),
            "href": f"/collection/{slugify(str(item.get('slug') or collection_id))}",
        })

    # Strip private filesystem fields from the objects returned by API methods.
    return {"tracks": tracks, "releases": releases, "collections": collections}


def get_tracks() -> list[dict[str, Any]]:
    return get_full_catalog()["tracks"]

def find_track(track_id: str) -> dict[str, Any] | None:
    for track in scan_tracks():
        if track["id"] == track_id:
            return track
    return None


def serializer() -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(app.config["SECRET_KEY"], salt="suno-listen-only-v1")


def derive_audio_key(token: str) -> bytes:
    secret = str(app.config["SECRET_KEY"]).encode("utf-8")
    return hmac.new(secret, ("suno-audio-key:" + token).encode("utf-8"), hashlib.sha256).digest()


def validate_same_origin() -> None:
    # Browser fetch requests should be same-origin. This is a speed bump, not DRM.
    origin = request.headers.get("Origin")
    if origin:
        parsed = urlparse(origin)
        host = parsed.netloc.lower()
        expected = request.host.lower()
        if host != expected:
            abort(403)
    fetch_site = request.headers.get("Sec-Fetch-Site", "")
    if fetch_site and fetch_site not in {"same-origin", "none"}:
        abort(403)


def validate_token(token: str) -> tuple[dict[str, Any], dict[str, Any]]:
    try:
        payload = serializer().loads(token, max_age=TOKEN_MAX_AGE)
    except SignatureExpired:
        abort(410, description="Sesi pemutaran berakhir. Tekan putar kembali.")
    except BadSignature:
        abort(403)

    if not isinstance(payload, dict) or payload.get("sid") != session.get("sid"):
        abort(403)
    track = find_track(str(payload.get("track", "")))
    if not track:
        abort(404)
    return payload, track


@app.before_request
def establish_session() -> None:
    if "sid" not in session:
        session["sid"] = secrets.token_urlsafe(24)
    if session.get("is_admin"):
        last_seen = float(session.get("admin_last_seen", 0) or 0)
        if time.time() - last_seen > ADMIN_SESSION_SECONDS:
            session.clear()
            session["sid"] = secrets.token_urlsafe(24)
            session["csrf_token"] = secrets.token_urlsafe(32)
        else:
            session["admin_last_seen"] = time.time()


@app.after_request
def security_headers(response):
    if request.path.startswith("/admin") or request.path.startswith("/api/admin"):
        response.headers["Cache-Control"] = "no-store, private, max-age=0"
        response.headers["Pragma"] = "no-cache"
    response.headers.setdefault(
        "Content-Security-Policy",
        "default-src 'self'; script-src 'self'; style-src 'self' https://fonts.googleapis.com; "
        "font-src 'self' https://fonts.gstatic.com; img-src 'self' data:; "
        "connect-src 'self'; media-src 'none'; object-src 'none'; base-uri 'self'; "
        "frame-ancestors 'none'; form-action 'self'",
    )
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "same-origin")
    response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
    response.headers.setdefault("Cross-Origin-Resource-Policy", "same-origin")
    if request.is_secure:
        response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
    return response


@app.get("/")
def index():
    return render_template("index.html", page_mode="home", page_slug="")


def render_catalog_page(mode: str, slug: str):
    catalog = get_full_catalog()
    title = "FALN99 — The Dark Within Us"
    description = "FALN99 — independent music exploring the human shadow through horror, rock, metal, blues, and other sounds."
    cover = "/static/images/faln99-master-artwork.webp"

    if mode == "release":
        item = next((release for release in catalog["releases"] if release["slug"] == slug), None)
        if item:
            title = f"{item['title']} — FALN99"
            description = item["description"] or f"{item['type'].upper()} release by FALN99. Listen to the tracklist on the official artist website."
            cover = item["cover"]
    elif mode == "track":
        item = next((track for track in catalog["tracks"] if track["id"] == slug), None)
        if item:
            title = f"{item['title']} — FALN99"
            description = item["description"] or f"Listen to {item['title']} by FALN99 on the official artist website."
            cover = item["cover"]
    elif mode == "collection":
        item = next((collection for collection in catalog["collections"] if collection["slug"] == slug), None)
        if item:
            title = f"{item['title']} — FALN99"
            description = item["description"] or f"A thematic collection from the FALN99 music archive: {item['title']}."
            cover = item["cover"]

    # Open Graph requires an absolute image URL for reliable social previews.
    image_url = request.url_root.rstrip("/") + cover
    return render_template(
        "index.html", page_mode=mode, page_slug=slug,
        page_title=title, page_description=description[:240], page_image=image_url,
    )


@app.get("/release/<slug>")
def release_page(slug: str):
    return render_catalog_page("release", slug)


@app.get("/track/<track_id>")
def track_page(track_id: str):
    return render_catalog_page("track", track_id)


@app.get("/collection/<slug>")
def collection_page(slug: str):
    return render_catalog_page("collection", slug)


@app.get("/api/site")
def api_site():
    return jsonify(get_site_config())


@app.get("/api/tracks")
def api_tracks():
    # Deliberately do not expose original audio paths, file names, or stream URLs.
    public_tracks = []
    for track in get_tracks():
        public_tracks.append({k: track[k] for k in (
            "id", "title", "artist", "album", "year", "genre", "description",
            "story", "credits", "themes", "moods", "track_number", "featured", "hidden_gem", "added_at", "release_id", "cover"
        )})
        public_tracks[-1]["href"] = f"/track/{track['id']}"
    return jsonify({"tracks": public_tracks})


@app.get("/api/catalog")
def api_catalog():
    catalog = get_full_catalog()
    return jsonify({
        "releases": [{k: release[k] for k in ("id", "slug", "title", "type", "year", "description", "theme", "cover", "tracks", "track_count", "genres", "href")} for release in catalog["releases"]],
        "collections": catalog["collections"],
    })


@app.post("/api/analytics/event")
def api_analytics_event():
    """Receive a tiny same-origin event and queue it without blocking playback."""
    validate_same_origin()
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"ok": False}), 400

    event_type = str(data.get("event") or "").strip()
    allowed_events = {"qualified_play", "completed", "track_view", "mood_explore", "release_view", "collection_view"}
    if event_type not in allowed_events:
        return jsonify({"ok": False}), 400

    # In-memory throttling only; the session value is never written to analytics storage.
    sid = str(session.get("sid") or "")
    now = time.time()
    recent = [stamp for stamp in _ANALYTICS_RATE.get(sid, []) if now - stamp < 600]
    if len(recent) >= 120:
        _ANALYTICS_RATE[sid] = recent
        return jsonify({"ok": False}), 429
    recent.append(now)
    _ANALYTICS_RATE[sid] = recent
    if len(_ANALYTICS_RATE) > 2000:
        for old_sid in list(_ANALYTICS_RATE)[:500]:
            _ANALYTICS_RATE.pop(old_sid, None)

    if event_type in {"qualified_play", "completed", "track_view"}:
        item_id = str(data.get("track_id") or "").strip()
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,119}", item_id):
            return jsonify({"ok": False}), 400
        label = ""
    elif event_type == "mood_explore":
        requested_mood = clean_text(data.get("mood"), 64).strip()
        if not requested_mood:
            return jsonify({"ok": False}), 400
        _raw_library, track_metadata, _release_data, _collection_data = load_library_data()
        allowed_moods = {
            str(mood).casefold(): str(mood)
            for meta in track_metadata.values() if isinstance(meta, dict)
            for mood in clean_themes(meta.get("moods", []))
        }
        label = allowed_moods.get(requested_mood.casefold(), "")
        if not label:
            return jsonify({"ok": False}), 400
        item_id = label.casefold()
    else:
        item_id = str(data.get("slug") or "").strip()
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,119}", item_id):
            return jsonify({"ok": False}), 400
        label = ""

    accepted = _enqueue_analytics(event_type, item_id, label)
    return jsonify({"ok": accepted}), (202 if accepted else 503)


@app.post("/api/playback/<track_id>")
def create_playback(track_id: str):
    validate_same_origin()
    track = find_track(track_id)
    if not track:
        abort(404)
    token = serializer().dumps({
        "track": track_id,
        "sid": session["sid"],
        "nonce": secrets.token_urlsafe(12),
    })
    chunks = math.ceil(track["size"] / CHUNK_SIZE)
    return jsonify({"token": token, "chunks": chunks, "chunk_size": CHUNK_SIZE})


@app.get("/api/playback/<token>/key")
def playback_key(token: str):
    validate_same_origin()
    validate_token(token)
    key = derive_audio_key(token)
    return jsonify({"key": base64.b64encode(key).decode("ascii"), "algorithm": "AES-GCM"})


@app.get("/api/playback/<token>/chunk/<int:chunk_index>")
def playback_chunk(token: str, chunk_index: int):
    validate_same_origin()
    payload, track = validate_token(token)
    total_chunks = math.ceil(track["size"] / CHUNK_SIZE)
    if chunk_index < 0 or chunk_index >= total_chunks:
        abort(404)

    plaintext = MEDIA_STORE.read_audio_range(
        track["filename"], chunk_index * CHUNK_SIZE, CHUNK_SIZE
    )
    if not plaintext:
        abort(404)

    key = derive_audio_key(token)
    nonce = hashlib.sha256(f"{payload['nonce']}:{chunk_index}".encode("utf-8")).digest()[:12]
    aad = f"{track['id']}:{chunk_index}".encode("utf-8")
    encrypted = AESGCM(key).encrypt(nonce, plaintext, aad)
    response = make_response(nonce + encrypted)
    response.headers["Content-Type"] = "application/octet-stream"
    response.headers["Cache-Control"] = "private, no-store, max-age=0"
    response.headers["Content-Disposition"] = "inline"
    return response


@app.get("/media/covers/<path:filename>")
def media_cover(filename: str):
    safe_name = Path(filename).name
    if not safe_name or safe_name != filename:
        abort(404)
    try:
        data, content_type = MEDIA_STORE.read_cover(safe_name)
    except FileNotFoundError:
        abort(404)
    except MediaStorageError:
        abort(503)
    response = make_response(data)
    response.headers["Content-Type"] = content_type
    response.headers["Cache-Control"] = "public, max-age=3600, stale-while-revalidate=86400"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


@app.get("/healthz")
def healthz():
    return jsonify({"ok": True}), 200


@app.get("/readyz")
def readyz():
    try:
        if DATA_BACKEND == "postgres":
            assert POSTGRES_STORE is not None
            POSTGRES_STORE.healthcheck()
            POSTGRES_STORE.ensure_schema()
        else:
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            probe = DATA_DIR / f".ready-{secrets.token_hex(4)}"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink(missing_ok=True)
        # This also verifies that required object-storage credentials and access work.
        MEDIA_STORE.list_audio()
        return jsonify({"ready": True}), 200
    except (OSError, MediaStorageError, PostgresStoreError) as exc:
        app.logger.warning("FALN99 readiness check failed: %s", exc)
        return jsonify({"ready": False}), 503


# ---------------------------------------------------------------------------
# Private owner panel
# ---------------------------------------------------------------------------
def admin_credentials() -> dict[str, str]:
    data = load_json(ADMIN_CREDENTIALS_FILE, {})
    return data if isinstance(data, dict) else {}


def write_json_atomic(path: Path, data: Any) -> None:
    if DATA_BACKEND == "postgres":
        key = _postgres_document_key(path)
        if key:
            assert POSTGRES_STORE is not None
            POSTGRES_STORE.set_document(key, data)
            return
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(temporary, path)


def get_admin_library() -> dict[str, Any]:
    raw, tracks, releases, collections = load_library_data()
    return {
        "tracks": tracks,
        "releases": releases,
        "collections": collections,
    }


def admin_error(status: int, message: str):
    return jsonify({"error": message}), status


def require_admin():
    if not session.get("is_admin"):
        return admin_error(401, "Sesi admin berakhir. Silakan masuk kembali.")
    return None


def require_admin_csrf():
    expected = str(session.get("csrf_token", ""))
    supplied = request.headers.get("X-CSRF-Token", "")
    if not expected or not supplied or not hmac.compare_digest(expected, supplied):
        return admin_error(403, "Token keamanan tidak valid. Muat ulang panel admin.")
    return None


def clean_text(value: Any, limit: int = 4000) -> str:
    return str(value or "").strip()[:limit]


def clean_themes(value: Any) -> list[str]:
    if isinstance(value, str):
        values = value.split(",")
    elif isinstance(value, list):
        values = value
    else:
        values = []
    result: list[str] = []
    for item in values:
        theme = clean_text(item, 80)
        if theme and theme.lower() not in {entry.lower() for entry in result}:
            result.append(theme)
        if len(result) >= 20:
            break
    return result


def safe_audio_filename(name: str) -> str:
    clean = secure_filename(Path(name).name)
    suffix = Path(clean).suffix.lower()
    if not clean or suffix not in SUPPORTED_AUDIO:
        raise ValueError("Format audio tidak didukung. Gunakan MP3, WAV, OGG, M4A, AAC, FLAC, atau WEBM.")
    return clean


def save_uploaded_cover(file_storage) -> str:
    if not file_storage or not file_storage.filename:
        return ""
    original = secure_filename(Path(file_storage.filename).name)
    suffix = Path(original).suffix.lower()
    allowed = {".png": (b"\x89PNG\r\n\x1a\n",), ".jpg": (b"\xff\xd8\xff",), ".jpeg": (b"\xff\xd8\xff",), ".webp": (b"RIFF",)}
    if suffix not in allowed:
        raise ValueError("Artwork harus berupa PNG, JPG, atau WebP.")
    data = file_storage.read(MAX_COVER_UPLOAD + 1)
    file_storage.stream.seek(0)
    if not data or len(data) > MAX_COVER_UPLOAD:
        raise ValueError("Ukuran artwork maksimal 10 MB.")
    if suffix == ".webp":
        valid = len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP"
    else:
        valid = any(data.startswith(signature) for signature in allowed[suffix])
    if not valid:
        raise ValueError("Isi file tidak cocok dengan format gambar yang dipilih.")
    stem = slugify(Path(original).stem)[:48]
    unique = secrets.token_hex(5)
    saved_name = f"{stem}-{unique}{suffix}"
    content_type = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp"}[suffix]
    MEDIA_STORE.put_cover(saved_name, data, content_type)
    return saved_name


def current_audio_names() -> set[str]:
    return MEDIA_STORE.audio_names()


def normalize_track_metadata(source: dict[str, Any], previous: dict[str, Any] | None = None) -> dict[str, Any]:
    previous = previous or {}
    return {
        "title": clean_text(source.get("title", previous.get("title", "")), 180),
        "artist": clean_text(source.get("artist", previous.get("artist", get_site_config()["artist_name"])), 120),
        "year": clean_text(source.get("year", previous.get("year", "")), 8),
        "genre": clean_text(source.get("genre", previous.get("genre", "Horror")), 80) or "Other",
        "description": clean_text(source.get("description", previous.get("description", "")), 1200),
        "story": clean_text(source.get("story", previous.get("story", "")), 5000),
        "credits": clean_text(source.get("credits", previous.get("credits", "")), 500),
        "themes": clean_themes(source.get("themes", previous.get("themes", []))),
        "moods": clean_themes(source.get("moods", previous.get("moods", []))),
        "track_number": clean_text(source.get("track_number", previous.get("track_number", "")), 8),
        "featured": source.get("featured", previous.get("featured", False)) is True or str(source.get("featured", previous.get("featured", False))).strip().lower() in {"1", "true", "yes", "on"},
        "hidden_gem": source.get("hidden_gem", previous.get("hidden_gem", False)) is True or str(source.get("hidden_gem", previous.get("hidden_gem", False))).strip().lower() in {"1", "true", "yes", "on"},
        "release_id": clean_text(source.get("release_id", previous.get("release_id", "")), 120),
        "album": clean_text(source.get("album", previous.get("album", "Single")), 180) or "Single",
        "cover": clean_text(source.get("cover", previous.get("cover", "")), 160),
    }


def admin_catalog_state() -> dict[str, Any]:
    library = get_admin_library()
    tracks = []
    media_info = {item["filename"]: item for item in MEDIA_STORE.list_audio()}
    for path_name in sorted(media_info, key=str.lower):
        meta = library["tracks"].get(path_name, {})
        if not isinstance(meta, dict):
            meta = {}
        tracks.append({
            "filename": path_name,
            "title": clean_text(meta.get("title") or Path(path_name).stem, 180),
            "artist": clean_text(meta.get("artist") or get_site_config()["artist_name"], 120),
            "year": clean_text(meta.get("year"), 8),
            "genre": clean_text(meta.get("genre") or "Other", 80),
            "description": clean_text(meta.get("description"), 1200),
            "story": clean_text(meta.get("story"), 5000),
            "credits": clean_text(meta.get("credits"), 500),
            "themes": clean_themes(meta.get("themes", [])),
            "moods": clean_themes(meta.get("moods", [])),
            "track_number": clean_text(meta.get("track_number"), 8),
            "featured": meta.get("featured", False) is True or str(meta.get("featured", "")).strip().lower() in {"1", "true", "yes", "on"},
            "hidden_gem": meta.get("hidden_gem", False) is True or str(meta.get("hidden_gem", "")).strip().lower() in {"1", "true", "yes", "on"},
            "release_id": clean_text(meta.get("release_id"), 120),
            "album": clean_text(meta.get("album") or "Single", 180),
            "cover": clean_text(meta.get("cover"), 160),
            "size": int(media_info[path_name].get("size") or 0),
        })
    return {
        "csrf_token": session.get("csrf_token", ""),
        "site": get_site_config(),
        "tracks": tracks,
        "releases": library["releases"],
        "collections": library["collections"],
        "formats": sorted(SUPPORTED_AUDIO),
    }


@app.get("/admin")
def admin_home():
    if not session.get("is_admin"):
        return redirect(url_for("admin_login"))
    return render_template("admin.html")


@app.get("/admin/login")
def admin_login():
    if session.get("is_admin"):
        return redirect(url_for("admin_home"))
    if "csrf_token" not in session:
        session["csrf_token"] = secrets.token_urlsafe(32)
    return render_template("admin_login.html", csrf_token=session["csrf_token"], configured=bool(admin_credentials().get("password_hash")))


@app.post("/admin/login")
def admin_login_post():
    ip = request.remote_addr or "unknown"
    now = time.time()
    attempts = [stamp for stamp in _LOGIN_ATTEMPTS.get(ip, []) if now - stamp < ADMIN_LOGIN_WINDOW]
    _LOGIN_ATTEMPTS[ip] = attempts
    if len(_LOGIN_ATTEMPTS) > 2048:
        stale_before = now - ADMIN_LOGIN_WINDOW
        for key in list(_LOGIN_ATTEMPTS):
            _LOGIN_ATTEMPTS[key] = [stamp for stamp in _LOGIN_ATTEMPTS[key] if stamp >= stale_before]
            if not _LOGIN_ATTEMPTS[key]:
                _LOGIN_ATTEMPTS.pop(key, None)
    if len(attempts) >= ADMIN_MAX_ATTEMPTS:
        return render_template("admin_login.html", csrf_token=session.get("csrf_token", ""), configured=bool(admin_credentials().get("password_hash")), error="Terlalu banyak percobaan. Coba lagi setelah 15 menit."), 429

    expected_csrf = str(session.get("csrf_token", ""))
    supplied_csrf = request.form.get("csrf_token", "")
    if not expected_csrf or not hmac.compare_digest(expected_csrf, supplied_csrf):
        return render_template("admin_login.html", csrf_token=expected_csrf, configured=bool(admin_credentials().get("password_hash")), error="Permintaan login tidak valid. Muat ulang halaman."), 403

    credentials = admin_credentials()
    username = clean_text(request.form.get("username"), 80)
    password = request.form.get("password", "")
    valid = bool(credentials.get("username") and credentials.get("password_hash"))
    valid = valid and hmac.compare_digest(username, str(credentials.get("username", "")))
    try:
        valid = valid and check_password_hash(str(credentials.get("password_hash", "")), password)
    except (ValueError, TypeError):
        valid = False

    if not valid:
        attempts.append(now)
        _LOGIN_ATTEMPTS[ip] = attempts
        return render_template("admin_login.html", csrf_token=expected_csrf, configured=bool(credentials.get("password_hash")), error="Nama pengguna atau kata sandi tidak cocok."), 401

    _LOGIN_ATTEMPTS.pop(ip, None)
    session.clear()
    session["sid"] = secrets.token_urlsafe(24)
    session["is_admin"] = True
    session["admin_last_seen"] = time.time()
    session["csrf_token"] = secrets.token_urlsafe(32)
    return redirect(url_for("admin_home"))


@app.post("/admin/logout")
def admin_logout():
    denied = require_admin()
    if denied:
        return denied
    denied = require_admin_csrf()
    if denied:
        return denied
    session.clear()
    session["sid"] = secrets.token_urlsafe(24)
    return jsonify({"ok": True})


@app.get("/api/admin/state")
def api_admin_state():
    denied = require_admin()
    if denied:
        return denied
    return jsonify(admin_catalog_state())


@app.get("/api/admin/analytics")
def api_admin_analytics():
    denied = require_admin()
    if denied:
        return denied

    try:
        days = int(request.args.get("days", "30"))
    except (TypeError, ValueError):
        days = 30
    days = max(7, min(90, days))
    start_day = (app_today() - timedelta(days=days - 1)).isoformat()
    _init_analytics_db()
    if DATA_BACKEND == "postgres":
        assert POSTGRES_STORE is not None
        rows = POSTGRES_STORE.read_analytics(start_day)
    else:
        with sqlite3.connect(ANALYTICS_DB, timeout=8) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                "SELECT day, event_type, item_id, label, count FROM analytics_daily WHERE day >= ? ORDER BY day",
                (start_day,),
            ).fetchall()

    catalog = get_full_catalog()
    track_by_id = {track["id"]: track for track in catalog["tracks"]}

    total_plays = total_completions = total_track_views = total_mood_explores = 0
    track_stats: dict[str, dict[str, int]] = {}
    genre_counts: dict[str, int] = {}
    mood_plays: dict[str, int] = {}
    mood_labels: dict[str, str] = {}
    mood_explores: dict[str, int] = {}
    release_views: dict[str, int] = {}
    collection_views: dict[str, int] = {}
    daily = {(app_today() - timedelta(days=offset)).isoformat(): 0 for offset in range(days - 1, -1, -1)}

    for row in rows:
        event_type = row["event_type"]
        item_id = row["item_id"]
        label = row["label"]
        count = int(row["count"] or 0)
        if event_type == "qualified_play":
            total_plays += count
            daily[row["day"]] = daily.get(row["day"], 0) + count
            stats = track_stats.setdefault(item_id, {"plays": 0, "completions": 0, "views": 0})
            stats["plays"] += count
            track = track_by_id.get(item_id)
            if track:
                genre = str(track.get("genre") or "Other")
                genre_counts[genre] = genre_counts.get(genre, 0) + count
                for mood in track.get("moods", []):
                    mood_key = str(mood).casefold()
                    mood_labels[mood_key] = str(mood)
                    mood_plays[mood_key] = mood_plays.get(mood_key, 0) + count
        elif event_type == "completed":
            total_completions += count
            track_stats.setdefault(item_id, {"plays": 0, "completions": 0, "views": 0})["completions"] += count
        elif event_type == "track_view":
            total_track_views += count
            track_stats.setdefault(item_id, {"plays": 0, "completions": 0, "views": 0})["views"] += count
        elif event_type == "mood_explore":
            total_mood_explores += count
            mood_key = item_id.casefold()
            mood_labels[mood_key] = label or item_id
            mood_explores[mood_key] = mood_explores.get(mood_key, 0) + count
        elif event_type == "release_view":
            release_views[item_id] = release_views.get(item_id, 0) + count
        elif event_type == "collection_view":
            collection_views[item_id] = collection_views.get(item_id, 0) + count

    top_tracks = []
    for track_id, stats in track_stats.items():
        track = track_by_id.get(track_id)
        if not track:
            continue
        top_tracks.append({
            "id": track_id, "title": track.get("title", "Untitled"),
            "artist": track.get("artist", "FALN99"), "genre": track.get("genre", "Other"),
            "cover": track.get("cover", ""), **stats,
        })
    top_tracks.sort(key=lambda item: (item["plays"], item["views"], item["completions"]), reverse=True)

    release_stats = []
    for release in catalog["releases"]:
        plays = sum(
            track_stats.get(track_id, {}).get("plays", 0)
            for track_id in release.get("tracks", [])
        )
        views = release_views.get(release["slug"], 0)
        if plays or views:
            release_stats.append({
                "id": release["id"], "title": release["title"], "type": release["type"],
                "cover": release["cover"], "plays": plays, "views": views,
            })
    release_stats.sort(key=lambda item: (item["plays"], item["views"]), reverse=True)

    collection_stats = []
    for collection in catalog["collections"]:
        views = collection_views.get(collection["slug"], 0)
        if views:
            collection_stats.append({
                "id": collection["id"], "title": collection["title"],
                "cover": collection["cover"], "views": views,
            })
    collection_stats.sort(key=lambda item: item["views"], reverse=True)

    moods = []
    for mood_key in set(mood_plays) | set(mood_explores):
        moods.append({
            "name": mood_labels.get(mood_key, mood_key),
            "plays": mood_plays.get(mood_key, 0),
            "explores": mood_explores.get(mood_key, 0),
        })
    moods.sort(key=lambda item: (item["plays"], item["explores"]), reverse=True)

    page_views = total_track_views + sum(release_views.values()) + sum(collection_views.values())
    return jsonify({
        "days": days,
        "summary": {
            "plays": total_plays, "completions": total_completions,
            "track_views": total_track_views, "page_views": page_views,
            "mood_explores": total_mood_explores,
            "active_tracks": sum(1 for item in top_tracks if item["plays"] > 0),
        },
        "daily": [{"day": day, "plays": count} for day, count in daily.items()],
        "top_tracks": top_tracks[:8],
        "genres": [{"name": name, "plays": count} for name, count in sorted(genre_counts.items(), key=lambda item: item[1], reverse=True)],
        "moods": moods[:10],
        "releases": release_stats[:8],
        "collections": collection_stats[:8],
    })


@app.post("/api/admin/covers")
def api_admin_upload_cover():
    denied = require_admin()
    if denied:
        return denied
    denied = require_admin_csrf()
    if denied:
        return denied
    try:
        filename = save_uploaded_cover(request.files.get("cover"))
        if not filename:
            return admin_error(400, "Pilih file artwork terlebih dahulu.")
        return jsonify({"filename": filename, "url": safe_cover(filename)})
    except ValueError as exc:
        return admin_error(400, str(exc))


@app.post("/api/admin/tracks")
def api_admin_create_track():
    denied = require_admin()
    if denied:
        return denied
    denied = require_admin_csrf()
    if denied:
        return denied
    audio = request.files.get("audio")
    if not audio or not audio.filename:
        return admin_error(400, "Pilih file audio terlebih dahulu.")
    try:
        filename = safe_audio_filename(audio.filename)
    except ValueError as exc:
        return admin_error(400, str(exc))
    if filename in current_audio_names():
        stem, suffix = Path(filename).stem, Path(filename).suffix
        filename = f"{stem}-{secrets.token_hex(3)}{suffix}"
    uploaded = False
    try:
        # Spool uploads to disk instead of holding the full audio file in RAM.
        with tempfile.SpooledTemporaryFile(max_size=8 * 1024 * 1024, mode="w+b") as staged:
            total = 0
            while True:
                piece = audio.stream.read(1024 * 1024)
                if not piece:
                    break
                total += len(piece)
                if total > MAX_AUDIO_UPLOAD:
                    limit_mb = MAX_AUDIO_UPLOAD / 1_000_000
                    return admin_error(400, f"Ukuran file audio melebihi batas {limit_mb:.0f} MB pada konfigurasi penyimpanan ini.")
                staged.write(piece)
            if total <= 0:
                return admin_error(400, "File audio kosong.")
            staged.seek(0)
            content_type = mimetypes.guess_type(filename)[0] or "application/octet-stream"
            MEDIA_STORE.put_audio(filename, staged, content_type)
            uploaded = True

        source = {key: request.form.get(key, "") for key in ("title", "artist", "year", "genre", "description", "story", "credits", "track_number")}
        source["themes"] = request.form.get("themes", "")
        source["moods"] = request.form.get("moods", "")
        source["featured"] = request.form.get("featured", "").strip().lower() in {"1", "true", "yes", "on"}
        source["hidden_gem"] = request.form.get("hidden_gem", "").strip().lower() in {"1", "true", "yes", "on"}
        source["album"] = "Single"
        cover = request.files.get("cover")
        if cover and cover.filename:
            source["cover"] = save_uploaded_cover(cover)
        library = get_admin_library()
        library["tracks"][filename] = normalize_track_metadata(source)
        write_json_atomic(LIBRARY_FILE, library)
        return jsonify({"ok": True, "filename": filename}), 201
    except (OSError, ValueError, MediaStorageError) as exc:
        if uploaded:
            try:
                MEDIA_STORE.delete_audio(filename)
            except Exception:
                pass
        return admin_error(400, str(exc) or "File gagal disimpan.")


@app.put("/api/admin/tracks/<path:filename>")
def api_admin_update_track(filename: str):
    denied = require_admin()
    if denied:
        return denied
    denied = require_admin_csrf()
    if denied:
        return denied
    if Path(filename).name != filename or filename not in current_audio_names():
        return admin_error(404, "File lagu tidak ditemukan.")
    source = request.get_json(silent=True)
    if not isinstance(source, dict):
        return admin_error(400, "Data lagu tidak valid.")
    library = get_admin_library()
    previous = library["tracks"].get(filename, {})
    library["tracks"][filename] = normalize_track_metadata(source, previous)
    cover_name = library["tracks"][filename].get("cover", "")
    if cover_name and Path(cover_name).name != cover_name:
        return admin_error(400, "Nama artwork tidak valid.")
    if cover_name and not MEDIA_STORE.cover_exists(cover_name):
        return admin_error(400, "Artwork yang dipilih tidak ditemukan.")
    write_json_atomic(LIBRARY_FILE, library)
    return jsonify({"ok": True})


@app.delete("/api/admin/tracks/<path:filename>")
def api_admin_delete_track(filename: str):
    denied = require_admin()
    if denied:
        return denied
    denied = require_admin_csrf()
    if denied:
        return denied
    if Path(filename).name != filename or filename not in current_audio_names():
        return admin_error(404, "File lagu tidak ditemukan.")
    library = get_admin_library()
    library["tracks"].pop(filename, None)
    for release in library["releases"]:
        if isinstance(release, dict):
            names = release.get("track_files", [])
            release["track_files"] = [name for name in names if name != filename] if isinstance(names, list) else []
    for collection in library["collections"]:
        if isinstance(collection, dict):
            names = collection.get("track_files", [])
            collection["track_files"] = [name for name in names if name != filename] if isinstance(names, list) else []
    try:
        MEDIA_STORE.delete_audio(filename)
        write_json_atomic(LIBRARY_FILE, library)
    except (OSError, MediaStorageError) as exc:
        return admin_error(500, f"Lagu gagal dihapus: {exc}")
    return jsonify({"ok": True})


@app.post("/api/admin/releases")
def api_admin_save_release():
    denied = require_admin()
    if denied:
        return denied
    denied = require_admin_csrf()
    if denied:
        return denied
    source = request.get_json(silent=True)
    if not isinstance(source, dict):
        return admin_error(400, "Data rilisan tidak valid.")
    title = clean_text(source.get("title"), 180)
    if not title:
        return admin_error(400, "Judul rilisan wajib diisi.")
    release_id = slugify(clean_text(source.get("id") or title, 120))
    kind = clean_text(source.get("type") or "album", 20).lower()
    if kind not in {"album", "ep", "single", "compilation"}:
        return admin_error(400, "Jenis rilisan tidak valid.")
    library = get_admin_library()
    existing = next((item for item in library["releases"] if isinstance(item, dict) and slugify(str(item.get("id") or item.get("title") or "")) == release_id), None)
    selected = source.get("track_files", [])
    if not isinstance(selected, list):
        return admin_error(400, "Susunan lagu tidak valid.")
    available = current_audio_names()
    track_files = []
    for item in selected:
        name = str(item)
        if name in available and name not in track_files:
            track_files.append(name)
    if not track_files:
        return admin_error(400, "Pilih setidaknya satu lagu untuk rilisan.")
    cover = clean_text(source.get("cover"), 160)
    if cover and (Path(cover).name != cover or not MEDIA_STORE.cover_exists(cover)):
        return admin_error(400, "File artwork rilisan tidak valid.")
    record = {
        "id": release_id,
        "slug": slugify(clean_text(source.get("slug") or release_id, 140)),
        "title": title,
        "type": kind,
        "year": clean_text(source.get("year"), 8),
        "description": clean_text(source.get("description"), 1600),
        "theme": clean_text(source.get("theme"), 120),
        "cover": cover,
        "track_files": track_files,
    }
    if existing:
        previous_files_value = existing.get("track_files", [])
        previous_files = previous_files_value if isinstance(previous_files_value, list) else []
        for filename in previous_files:
            if filename not in track_files:
                meta = library["tracks"].get(filename, {})
                if isinstance(meta, dict) and meta.get("release_id") == release_id:
                    meta["release_id"] = ""
                    meta["album"] = "Single"
        existing.clear()
        existing.update(record)
    else:
        library["releases"].append(record)
    for other in library["releases"]:
        if not isinstance(other, dict) or slugify(str(other.get("id", ""))) == release_id:
            continue
        other_files = other.get("track_files", [])
        other["track_files"] = [name for name in other_files if name not in track_files] if isinstance(other_files, list) else []
    for filename in track_files:
        meta = library["tracks"].setdefault(filename, {})
        if not isinstance(meta, dict):
            meta = {}
        meta["release_id"] = release_id
        meta["album"] = title
    write_json_atomic(LIBRARY_FILE, library)
    return jsonify({"ok": True, "id": release_id})


@app.delete("/api/admin/releases/<release_id>")
def api_admin_delete_release(release_id: str):
    denied = require_admin()
    if denied:
        return denied
    denied = require_admin_csrf()
    if denied:
        return denied
    library = get_admin_library()
    normalized_id = slugify(release_id)
    remaining = []
    for release in library["releases"]:
        if not isinstance(release, dict) or slugify(str(release.get("id") or release.get("title") or "")) != normalized_id:
            remaining.append(release)
            continue
        for filename in release.get("track_files", []):
            meta = library["tracks"].get(filename, {})
            if isinstance(meta, dict) and meta.get("release_id") == normalized_id:
                meta["release_id"] = ""
                meta["album"] = "Single"
    library["releases"] = remaining
    write_json_atomic(LIBRARY_FILE, library)
    return jsonify({"ok": True})


@app.post("/api/admin/collections")
def api_admin_save_collection():
    denied = require_admin()
    if denied:
        return denied
    denied = require_admin_csrf()
    if denied:
        return denied
    source = request.get_json(silent=True)
    if not isinstance(source, dict):
        return admin_error(400, "Data koleksi tidak valid.")
    title = clean_text(source.get("title"), 180)
    if not title:
        return admin_error(400, "Nama koleksi wajib diisi.")
    collection_id = slugify(clean_text(source.get("id") or title, 120))
    available = current_audio_names()
    selected = source.get("track_files", [])
    track_files = []
    if isinstance(selected, list):
        for item in selected:
            name = str(item)
            if name in available and name not in track_files:
                track_files.append(name)
    if not track_files:
        return admin_error(400, "Pilih setidaknya satu lagu untuk koleksi.")
    cover = clean_text(source.get("cover"), 160)
    if cover and (Path(cover).name != cover or not MEDIA_STORE.cover_exists(cover)):
        return admin_error(400, "File artwork koleksi tidak valid.")
    record = {
        "id": collection_id,
        "slug": slugify(clean_text(source.get("slug") or collection_id, 140)),
        "title": title,
        "theme": clean_text(source.get("theme") or "CURATED COLLECTION", 120),
        "description": clean_text(source.get("description"), 1600),
        "cover": cover,
        "track_files": track_files,
    }
    library = get_admin_library()
    existing = next((item for item in library["collections"] if isinstance(item, dict) and slugify(str(item.get("id") or item.get("title") or "")) == collection_id), None)
    if existing:
        existing.clear()
        existing.update(record)
    else:
        library["collections"].append(record)
    write_json_atomic(LIBRARY_FILE, library)
    return jsonify({"ok": True, "id": collection_id})


@app.delete("/api/admin/collections/<collection_id>")
def api_admin_delete_collection(collection_id: str):
    denied = require_admin()
    if denied:
        return denied
    denied = require_admin_csrf()
    if denied:
        return denied
    library = get_admin_library()
    normalized_id = slugify(collection_id)
    library["collections"] = [item for item in library["collections"] if not isinstance(item, dict) or slugify(str(item.get("id") or item.get("title") or "")) != normalized_id]
    write_json_atomic(LIBRARY_FILE, library)
    return jsonify({"ok": True})


@app.put("/api/admin/site")
def api_admin_update_site():
    denied = require_admin()
    if denied:
        return denied
    denied = require_admin_csrf()
    if denied:
        return denied
    source = request.get_json(silent=True)
    if not isinstance(source, dict):
        return admin_error(400, "Data identitas artist tidak valid.")
    current = get_site_config()
    limits = {"artist_name": 80, "tagline": 180, "bio": 2000, "library_description": 600, "footer_note": 180, "location": 140, "accent": 7}
    for key, limit in limits.items():
        if key in source:
            value = clean_text(source[key], limit)
            if key == "accent" and not re.fullmatch(r"#[0-9a-fA-F]{6}", value):
                return admin_error(400, "Warna aksen harus berupa kode HEX, contoh #bd493f.")
            current[key] = value
    write_json_atomic(CONFIG_FILE, current)
    return jsonify({"ok": True})


@app.errorhandler(PostgresStoreError)
def postgres_store_unavailable(error):
    app.logger.warning("FALN99 PostgreSQL request failed: %s", error)
    return jsonify({"error": "Penyimpanan data FALN99 sementara tidak tersedia. Silakan coba lagi."}), 503


@app.errorhandler(MediaStorageError)
def media_storage_unavailable(error):
    app.logger.warning("FALN99 media storage request failed: %s", error)
    return jsonify({"error": "Penyimpanan media sementara tidak dapat diakses. Silakan coba lagi."}), 503


@app.errorhandler(413)
def too_large(_error):
    return jsonify({"error": "Permintaan terlalu besar."}), 413


@app.errorhandler(403)
def forbidden(_error):
    return jsonify({"error": "Akses tidak diizinkan."}), 403


@app.errorhandler(404)
def not_found(_error):
    return jsonify({"error": "Konten tidak ditemukan."}), 404


@app.errorhandler(410)
def expired(_error):
    return jsonify({"error": "Sesi pemutaran berakhir. Tekan putar kembali."}), 410


if __name__ == "__main__":
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    MUSIC_DIR.mkdir(exist_ok=True)
    COVERS_DIR.mkdir(parents=True, exist_ok=True)
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", "5001")), debug=False)
