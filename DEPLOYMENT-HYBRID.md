# FALN99 v1.9 — Hybrid Deployment

Paket ini melanjutkan baseline stabil v1.7 dan persiapan media object storage v1.8. Pilihan layanan yang sudah disiapkan pengguna adalah **Supabase Private Storage + Supabase PostgreSQL**.

## Arsitektur

- **Backend Flask/Gunicorn**: halaman website, Owner Panel, streaming API, token pemutaran, enkripsi AES-GCM, serta API analitik.
- **Supabase Storage (bucket privat)**: audio dan artwork melalui S3-compatible API.
- **Supabase PostgreSQL**: katalog `library`, identitas `site`, hash akun admin, dan agregat analitik harian.

Backend tidak lagi bergantung pada disk persisten untuk metadata/analitik ketika `DATA_BACKEND=postgres`. `SUNO_ARTIST_SECRET` harus disediakan sebagai environment secret stabil.

## Yang berubah di v1.9

- Adapter PostgreSQL Supabase untuk dokumen katalog, konfigurasi artist, kredensial admin, dan analitik.
- Dua tabel privat dengan RLS aktif dan tanpa policy akses publik.
- Migrasi idempotent dari JSON lokal + SQLite analytics ke PostgreSQL.
- Inisialisasi skema PostgreSQL lokal atau melalui SQL Editor.
- Setup akun admin kompatibel dengan PostgreSQL.
- Penguji S3 byte-range GET tambahan untuk jalur streaming chunk.
- Batas upload audio 48.000.000 byte saat memakai S3, menyesuaikan margin di bawah limit bucket 50 MB yang ditampilkan dashboard.
- Transfer object diatur ke single PUT untuk file dalam batas 48 MB agar tidak memulai multipart upload.

## File penting

- `postgres_store.py` — adapter PostgreSQL.
- `supabase_schema.sql` — skema tabel/RLS.
- `init_supabase_db.py` — membuat dan memeriksa skema.
- `migrate_to_supabase.py` — migrasi JSON + SQLite.
- `migrate_media_to_s3.py` — migrasi audio/artwork.
- `test_supabase_range.py` — pengujian byte-range.
- `SUPABASE-SETUP.md` — panduan lengkap dari pengisian `.env` sampai uji lokal.

Baca **SUPABASE-SETUP.md** sebelum menjalankan migrasi. Jangan hapus data lokal sebelum seluruh proses dan pemeriksaan berhasil.
