# FALN99 v1.9.2 — Persiapan Migrasi Media

Paket ini melanjutkan migrasi setelah PostgreSQL dan Supabase Storage berhasil diuji. Versi aplikasi tetap v1.9.1; tambahan utama adalah pemeriksaan ulang metadata dan migrasi audio/artwork yang aman.

## A. Verifikasi ulang metadata (read-only)

Karena laporan akhir migrasi metadata sebelumnya tidak tersimpan, jalankan `verify_metadata_after_migration_windows.bat` terlebih dahulu. Masukkan folder instalasi sumber yang sama dengan dry-run sebelumnya, misalnya `C:\Users\USER\Downloads\suno_artist_site`.

Pastikan `TARGET site`, `TARGET library`, dan `TARGET admin_credentials` menunjukkan `SUDAH SAMA` (bila file admin memang ada di sumber), serta konflik agregat bernilai 0. Jika ada `BERBEDA`, `BELUM ADA`, atau konflik, berhenti. Perintah ini hanya menjalankan `migrate_to_supabase.py --dry-run`, jadi tidak mengubah data.

## B. Dry-run media

Jalankan `migrate_media_to_s3_windows.bat` dan masukkan folder sumber yang sama. Pastikan `.env` lokal berisi `S3_ENDPOINT_URL`, `S3_REGION=ap-southeast-1`, `S3_BUCKET=faln99-private-media`, `S3_ACCESS_KEY_ID`, `S3_SECRET_ACCESS_KEY`, dan `S3_KEY_PREFIX=faln99`.

Dry-run akan memeriksa:
- file audio dan artwork lokal;
- file audio yang benar-benar terdaftar di `library.json`;
- file audio yang belum memiliki metadata;
- ukuran serta SHA-256 lokal;
- object yang sudah ada di bucket dan perbandingan SHA-256;
- object tambahan pada prefix bucket.

Dry-run tidak mengunggah, menimpa, atau menghapus object. Opsi `--dry-run` kini didukung secara eksplisit oleh skrip; jika `--execute` tidak diberikan, mode read-only tetap menjadi perilaku default.

**Catatan tentang hitungan sebelumnya:** dry-run metadata lama menghitung semua file biasa di folder `music/`, tanpa memfilter ekstensi. Jadi angka 3 belum membuktikan ada satu lagu tanpa metadata; file petunjuk `.txt` juga bisa ikut terhitung. v1.9.2 hanya menghitung ekstensi audio yang didukung (`mp3`, `wav`, `ogg`, `oga`, `m4a`, `aac`, `flac`, `webm`). Daftar nama yang benar-benar belum terdaftar akan ditampilkan dan tidak diunggah secara default. Periksa daftar itu sebelum memutuskan memakai `--include-orphans`.

## C. Batas ukuran

Bucket Anda menampilkan default limit 50 MB. Untuk margin aman, setiap file dibatasi 48.000.000 bytes. File kosong atau melebihi batas akan menghentikan upload sebelum proses dimulai.

## D. Upload setelah dry-run disetujui

Jalankan dari Command Prompt pada folder paket:

```bat
.venv\Scripts\python.exe migrate_media_to_s3.py --source-data "C:\Users\USER\Downloads\suno_artist_site" --execute
```

Konfirmasi yang diminta harus diketik tepat `UPLOAD FALN99 MEDIA`.

Untuk memasukkan file audio yang belum memiliki metadata, hanya setelah diperiksa:

```bat
.venv\Scripts\python.exe migrate_media_to_s3.py --source-data "C:\Users\USER\Downloads\suno_artist_site" --execute --include-orphans
```

Jangan gunakan `--overwrite` pada migrasi pertama. Object yang sudah identik akan dilewati; object yang berbeda akan dilaporkan sebagai konflik.

## E. Verifikasi dan keselamatan

Setiap upload diverifikasi dengan HEAD, GET penuh, ukuran, dan SHA-256. Skrip menulis manifest privat di folder `migration_reports/`. File lokal tidak dihapus, diubah nama, atau dipindahkan.

Jangan aktifkan `MEDIA_STORAGE=s3` sampai seluruh media terverifikasi, tidak ada object audio asing di prefix, dan artwork yang direferensikan sudah tersedia. Setelah itu jalankan website lokal dengan `DATA_BACKEND=postgres` dan `MEDIA_STORAGE=s3` dan uji seluruh fitur.

Jangan kirim `.env`, kredensial, arsip backup, atau manifest yang berisi nama/path file ke chat.
