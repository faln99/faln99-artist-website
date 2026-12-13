# FALN99 v1.9.2 — Media Migration Preparation

Paket ini melanjutkan migrasi setelah PostgreSQL dan S3 Supabase berhasil diuji. Baseline aplikasi tetap v1.9.1; tambahan utama adalah inventarisasi media dan migrasi audio/artwork yang aman.

## Penting: metadata sudah dimigrasikan menurut hasil pengguna, tetapi laporan akhir belum disimpan

Sebelum mengunggah media, jalankan pemeriksaan ulang metadata (read-only) agar kita memiliki bukti bahwa `site`, `library`, `admin_credentials` dan agregat analitik cocok dengan sumber lokal.

1. Ekstrak paket ini ke folder baru.
2. Salin `.env` dari paket v1.9.1 ke folder proyek baru. Jangan kirim atau unggah `.env`.
3. Jalankan `verify_metadata_after_migration_windows.bat`.
4. Masukkan folder sumber yang sama dengan dry-run sebelumnya, misalnya `C:\Users\USER\Downloads\suno_artist_site`.
5. Pastikan `TARGET site`, `TARGET library`, dan `TARGET admin_credentials` menunjukkan `SUDAH SAMA` (jika file admin memang ada di sumber). Pastikan konflik agregat bernilai 0. Jika ada `BERBEDA`, `BELUM ADA`, atau konflik, berhenti dan periksa sebelum migrasi media.

Verifikasi ini menggunakan `migrate_to_supabase.py --dry-run`; tidak ada data yang ditulis atau ditimpa.

## 1. Dry-run media

Jalankan `migrate_media_to_s3_windows.bat` dan masukkan folder sumber FALN99 yang sama. Pastikan `.env` berisi konfigurasi berikut, tanpa menampilkan nilainya di log/chat:

```env
S3_ENDPOINT_URL=...
S3_REGION=ap-southeast-1
S3_BUCKET=faln99-private-media
S3_ACCESS_KEY_ID=...
S3_SECRET_ACCESS_KEY=...
S3_KEY_PREFIX=faln99
```

Tanpa `--execute`, skrip selalu berjalan read-only. Dry-run:

- membaca `library.json` untuk membedakan file audio yang terdaftar dari audio yang belum memiliki metadata;
- memeriksa audio di `music/` dan artwork di `static/covers/`;
- menghitung ukuran dan SHA-256 lokal;
- memeriksa objek tujuan lewat HEAD dan mengunduh objek yang sudah ada untuk membandingkan SHA-256;
- menampilkan objek tambahan yang sudah ada di prefix bucket;
- tidak mengunggah, menimpa, atau menghapus objek.

### Catatan tentang hitungan file dari dry-run sebelumnya

Dry-run metadata sebelumnya menampilkan 3 file pada folder `music/` dan 2 track metadata. Namun, skrip migrasi metadata lama menghitung **semua file biasa** di folder `music/` tanpa memfilter ekstensi audio. Karena paket awal juga dapat berisi file petunjuk seperti `LETakkan_LAGU_DI_SINI.txt`, angka 3 tersebut belum membuktikan ada satu lagu yang belum memiliki metadata.

v1.9.2 sekarang hanya menghitung ekstensi audio yang didukung (`mp3`, `wav`, `ogg`, `oga`, `m4a`, `aac`, `flac`, `webm`) dan menampilkan nama file yang benar-benar belum terdaftar. File audio orphan tetap **tidak diunggah secara default**. Periksa daftar hasil dry-run sebelum memutuskan apakah perlu `--include-orphans`.

File audio bersarang di subfolder `music/` akan dilaporkan tetapi tidak dimigrasikan. Aplikasi saat ini memindai file audio di tingkat teratas `music/` saja.

## 2. Batas ukuran

Bucket yang dibuat pengguna menampilkan default limit 50 MB. Agar ada margin, skrip membatasi setiap objek pada 48.000.000 bytes. File kosong atau di atas batas tersebut akan menghentikan proses sebelum upload.

## 3. Jalankan upload setelah dry-run diperiksa

Buka Command Prompt pada folder paket dan jalankan:

```bat
.venv\Scripts\python.exe migrate_media_to_s3.py --source-data "C:\Users\USER\Downloads\suno_artist_site" --execute
```

Skrip hanya memilih audio yang direferensikan dalam metadata serta artwork lokal. Sebelum upload, skrip meminta konfirmasi tepat:

```text
UPLOAD FALN99 MEDIA
```

Untuk menyertakan file audio yang belum terdaftar, tambahkan `--include-orphans` hanya setelah Anda memeriksa nama file dan memutuskan file itu memang bagian katalog:

```bat
.venv\Scripts\python.exe migrate_media_to_s3.py --source-data "C:\Users\USER\Downloads\suno_artist_site" --execute --include-orphans
```

Jangan gunakan `--overwrite` pada migrasi pertama. Jika object dengan key sama tetapi ukuran/hash berbeda, migrasi berhenti dan meminta pemeriksaan manual.

## 4. Verifikasi

Setiap file yang diunggah akan diperiksa dengan:

1. HEAD untuk ukuran object.
2. GET penuh dari object storage.
3. Perbandingan SHA-256 byte demi byte.

Objek yang sudah identik akan dilewati. Dengan demikian, proses dapat diulang setelah kegagalan parsial tanpa mengunggah ulang objek identik.

Skrip membuat manifest lokal pada `migration_reports/` berisi nama, key, ukuran, SHA-256, serta status verifikasi. Manifest bukan rahasia akses, tetapi dapat mengungkap nama file; simpan secara privat.

## 5. Jangan aktifkan remote storage dahulu

Setelah media upload lulus, jangan langsung mengganti environment website ke `MEDIA_STORAGE=s3` sebelum:

- semua audio yang dimaksud terunggah;
- tidak ada objek audio tak dikenal di `faln99/audio/`;
- setiap artwork yang direferensikan tersedia;
- tidak ada konflik atau kegagalan checksum.

Setelah semua benar, pengujian berikutnya adalah menjalankan aplikasi lokal dengan `DATA_BACKEND=postgres` dan `MEDIA_STORAGE=s3`, lalu menguji halaman publik, Owner Panel, pemutaran, byte-range streaming, artwork, rekomendasi, mood explorer, dan analitik.

## 6. Data lokal tetap aman

Skrip tidak menghapus, mengganti nama, memindahkan, atau mengubah MP3/artwork sumber. Jangan hapus folder lokal, SQLite, backup migrasi metadata, `.env`, atau kunci aplikasi sampai seluruh website cloud lolos pengujian end-to-end.
