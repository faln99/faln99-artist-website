# FALN99 — Supabase PostgreSQL + Private Storage Setup

Panduan ini menyiapkan penyimpanan media dan data aplikasi sebelum memilih/memasang backend hosting. Tidak ada kredensial yang perlu dikirim melalui chat.

## 1. Nilai project yang sudah dikonfirmasi

| Item | Nilai |
|---|---|
| Project Reference | `ygjrfnepozgqsupdkahy` |
| Storage bucket | `faln99-private-media` |
| Bucket visibility | Private |
| S3 endpoint | `https://ygjrfnepozgqsupdkahy.storage.supabase.co/storage/v1/s3` |
| S3 region | `ap-southeast-1` |
| S3 addressing style | `path` |
| Object key prefix | `faln99/` |
| Bucket displayed object limit | 50 MB (dashboard) |

Kunci S3 telah diuji oleh pengguna untuk upload, HEAD, LIST, GET, dan DELETE. Byte-range GET juga telah diuji pada tiga rentang byte berbeda dan dinyatakan LULUS. Objek percobaan berhasil dihapus.

## 2. Ambil connection string PostgreSQL

1. Buka Supabase Dashboard → project `faln99-prod`.
2. Pilih **Connect**.
3. Pilih **Session pooler** (bukan REST/Data API).
4. Salin URI connection string PostgreSQL yang ditampilkan.
5. Simpan hanya pada `.env` lokal untuk persiapan, lalu masukkan sebagai secret `SUPABASE_DB_URL` pada backend hosting nanti.

Gunakan Session Pooler untuk backend Flask yang memiliki beberapa thread dan koneksi yang bertahan. Jika dashboard hanya menampilkan Direct Connection, periksa apakah host yang nanti dipilih mendukung jalur IPv6; bila tidak, gunakan Session Pooler.

URI biasanya memuat username, password, host, port, dan database. Jika password berisi karakter khusus, gunakan URI persis dari Supabase atau pastikan karakter tersebut sudah di-URL-encode. Koneksi driver memakai TLS `sslmode=require`.

**Jangan kirim URI database ke chat.** URI memuat password database.

## 3. Buat file `.env` lokal

Salin `.env.production.example` menjadi `.env`, lalu isi nilai berikut:

```env
DATA_BACKEND=postgres
SUPABASE_DB_URL=PASTE_SESSION_POOLER_URI_DI_SINI

MEDIA_STORAGE=s3
S3_ENDPOINT_URL=https://ygjrfnepozgqsupdkahy.storage.supabase.co/storage/v1/s3
S3_BUCKET=faln99-private-media
S3_REGION=ap-southeast-1
S3_ACCESS_KEY_ID=ISI_ACCESS_KEY_ID_LOKAL
S3_SECRET_ACCESS_KEY=ISI_SECRET_ACCESS_KEY_LOKAL
S3_KEY_PREFIX=faln99
S3_ADDRESSING_STYLE=path

DEPLOYMENT_ENV=development
COOKIE_SECURE=false
USE_PROXY_FIX=false
PORT=5001
SUNO_ARTIST_SECRET=BUAT_SECRET_RANDOM_PANJANG
FALN99_MAX_AUDIO_UPLOAD=48000000
S3_MAX_OBJECT_SIZE=48000000
FALN99_UTC_OFFSET_HOURS=7
```

Generate `SUNO_ARTIST_SECRET` pada komputer sendiri:

```bash
python -c "import secrets; print(secrets.token_hex(48))"
```

Jangan kirim file `.env`, URI database, S3 key, atau secret kepada siapa pun. `.env` sudah dikecualikan dari ZIP/repository.

### Mengapa batas upload disetel 48 MB?

Dashboard bucket Anda menampilkan batas 50 MB. Aplikasi membatasi upload audio dan migrasi media ke 48.000.000 byte untuk memberi sedikit ruang aman di bawah batas objek 50 MB. File yang lebih besar akan dilewati dan dilaporkan, bukan dipotong. Perbesar batas hanya setelah pengaturan bucket dan dukungan paket Supabase Anda dipastikan.

## 4. Inisialisasi tabel PostgreSQL

Dua cara tersedia:

### Cara A — Script lokal (disarankan)

Jalankan:

```bat
init_supabase_db_windows.bat
```

Script membuat virtual environment bila belum ada, memasang dependensi cloud, menghubungkan ke Supabase, lalu membuat dua tabel dengan RLS aktif dan tanpa policy publik.

### Cara B — SQL Editor

Alternatifnya, buka Supabase → SQL Editor, lalu jalankan isi file `supabase_schema.sql`.

Tabel yang dibuat:

- `public.faln99_documents` — dokumen JSONB untuk katalog, identitas artist, dan hash kredensial admin.
- `public.faln99_analytics_daily` — agregat analitik harian.

RLS diaktifkan dan akses `PUBLIC`, `anon`, serta `authenticated` dicabut. Backend mengakses database melalui koneksi PostgreSQL server-side, bukan Data API. Oleh karena itu, **Data API boleh tetap nonaktif**.

## 5. Migrasikan metadata dan analitik

Hentikan aplikasi FALN99 lama terlebih dahulu agar tidak ada perubahan katalog/analitik selama salinan dibuat. Gunakan folder instalasi lama yang benar-benar menyimpan data Anda, bukan folder paket migrasi baru yang masih berisi katalog kosong.

Jalankan `migrate_to_supabase_windows.bat`, atau secara manual:

```bash
python migrate_to_supabase.py --source "C:\PATH\KE\INSTALASI\FALN99-LAMA" --dry-run
```

Dry-run hanya membaca sumber dan memeriksa koneksi/target PostgreSQL; tidak membuat backup dan tidak menulis data. Periksa nama artist, jumlah metadata track, rilisan, koleksi, file audio, artwork, dan agregat analitik. Jika ringkasannya benar, jalankan:

```bash
python migrate_to_supabase.py --source "C:\PATH\KE\INSTALASI\FALN99-LAMA"
```

Script meminta konfirmasi dengan mengetik `MIGRATE FALN99`. Sebelum menulis ke Supabase, script membuat arsip privat di `migration_backups/` yang berisi file metadata sumber, `.admin_credentials.json` jika ada, `.secret_key` jika ada, dan snapshot SQLite konsisten yang mencakup transaksi WAL yang telah di-commit. Arsip tidak menyertakan `.env`, password database, maupun S3 credentials. **Backup dapat berisi hash admin dan secret aplikasi; simpan secara privat dan jangan unggah ke chat/repository publik.**

Script memindahkan `site.json`, `library.json`, `.admin_credentials.json`, dan agregat `analytics.sqlite3` bila tersedia. Data target yang identik dilewati. Data target yang berbeda tidak ditimpa secara default dan dilaporkan sebagai konflik. `--overwrite` hanya digunakan jika Anda telah memastikan sumber lokal adalah versi yang benar dan memang ingin mengganti dokumen/agregat target. Setelah migrasi, script membaca kembali dokumen dan agregat dari PostgreSQL untuk verifikasi.

File sumber lokal tidak dihapus atau diubah. Simpan backup dan folder instalasi lama sampai seluruh validasi website selesai.

Jika `.admin_credentials.json` tidak tersedia, setelah migrasi jalankan `setup_admin.bat` dari paket baru dengan `DATA_BACKEND=postgres` di `.env` untuk membuat akun admin langsung di PostgreSQL.

## 6. Migrasikan audio dan artwork

Gunakan folder instalasi lama sebagai sumber, bukan folder paket baru yang masih berisi katalog contoh/kosong.

Dry-run:

```bash
python migrate_media_to_s3.py --source-data "C:\PATH\KE\INSTALASI\FALN99-LAMA" --dry-run
```

Periksa nama dan ukuran setiap objek. Lalu upload:

```bash
python migrate_media_to_s3.py --source-data "C:\PATH\KE\INSTALASI\FALN99-LAMA"
```

Audio disimpan pada `faln99/audio/`, artwork pada `faln99/covers/`. Script memeriksa ukuran objek lewat HEAD setelah upload. File yang melebihi 48.000.000 byte dilaporkan sebagai gagal agar tidak diam-diam tertinggal. Script membandingkan ukuran untuk mendeteksi object yang sudah ada; ukuran sama bukan bukti checksum konten identik. Gunakan `--overwrite` hanya saat memang perlu mengganti object.

Jangan hapus folder lagu lokal sebelum semua object berhasil diverifikasi dan website diuji.

## 7. Tes byte-range wajib sebelum streaming

Jalankan:

```bat
test_supabase_range_windows.bat
```

Tes ini mengunggah data biner sementara 2 MiB, meminta tiga rentang byte dari tengah dan bagian akhir object, membandingkan isi serta panjangnya, lalu menghapus object.

Hasil yang diharapkan:

`HASIL: BYTE-RANGE GET BERFUNGSI.`

Ini adalah pemeriksaan khusus untuk cara kerja player FALN99. Jika gagal, jangan migrasikan audio dulu; simpan pesan error tanpa menyertakan kredensial.

## 8. Uji backend lokal yang terhubung ke Supabase

Setelah metadata dan media selesai dimigrasikan, jalankan:

```bat
run_windows.bat
```

Buka `http://127.0.0.1:5001`.

Periksa:

1. `/readyz` menghasilkan status `200`.
2. Katalog menampilkan jumlah lagu yang sesuai.
3. Putar lagu dari beberapa bagian (awal, tengah, akhir) untuk memverifikasi byte-range.
4. Artwork album dan single tampil.
5. Login Owner Panel berhasil menggunakan akun lama.
6. Uji satu upload audio kecil dan satu upload artwork kecil.
7. Uji event analitik, buka dashboard analitik, lalu restart aplikasi dan pastikan data tetap ada.
8. Hapus hanya lagu uji melalui Owner Panel dan pastikan object uji terhapus dari bucket.

Pada tahap ini browser terhubung ke Supabase tetapi Flask masih berjalan di komputer lokal. Ini **belum** publikasi internet.

## 9. Environment variables backend produksi

Masukkan variabel ini ke pengaturan environment/secrets host nanti. Jangan masukkan `.env` ke repository.

```env
DATA_BACKEND=postgres
SUPABASE_DB_URL=...                 # Session Pooler URI, rahasia
MEDIA_STORAGE=s3
S3_ENDPOINT_URL=https://ygjrfnepozgqsupdkahy.storage.supabase.co/storage/v1/s3
S3_BUCKET=faln99-private-media
S3_REGION=ap-southeast-1
S3_ACCESS_KEY_ID=...                # rahasia
S3_SECRET_ACCESS_KEY=...            # rahasia
S3_KEY_PREFIX=faln99
S3_ADDRESSING_STYLE=path
DEPLOYMENT_ENV=production
COOKIE_SECURE=true
USE_PROXY_FIX=true                 # sesuaikan topologi reverse proxy host
PORT=8080
SUNO_ARTIST_SECRET=...              # secret acak yang stabil
FALN99_MAX_AUDIO_UPLOAD=48000000
S3_MAX_OBJECT_SIZE=48000000
FALN99_UTC_OFFSET_HOURS=7
```

`SUPABASE_DB_URL`, S3 keys, dan `SUNO_ARTIST_SECRET` hanya boleh tersedia pada proses backend. Jangan pernah kirim ke JavaScript/browser atau Data API.

## 10. Batasan yang masih berlaku

- Audio tetap melewati Flask agar potongan bisa dienkripsi AES-GCM. Egress backend masih digunakan.
- Object Storage terpisah tidak berarti semua bandwidth audio otomatis ditangani Supabase.
- Bucket dan database tetap memerlukan backup. Supabase free tier dapat memiliki batas kuota, masa pause, atau aturan pemakaian; periksa dashboard plan sebelum publikasi.
- SQLite tidak lagi dipakai untuk analitik dalam `DATA_BACKEND=postgres`; agregat disimpan di PostgreSQL.
- Backend masih dijalankan satu Gunicorn worker dengan beberapa thread agar antrean analitik in-process tidak terpecah. Scaling beberapa instance memerlukan penyesuaian antrean/event worker.
- Proteksi audio mempersulit pengunduhan langsung, bukan DRM absolut.
- Belum ada host publik yang dipilih. Persiapan ini tidak mempublikasikan aplikasi secara otomatis.
