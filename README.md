# FALN99 Artist Website — Supabase Cloud Build (v1.9.3)

This is the deployment source tree for the FALN99 Flask application. It is intended for a **private GitHub repository** and Render Web Service deployment.

## Included
- Flask application and templates
- Supabase PostgreSQL metadata/analytics adapter
- Private Supabase S3-compatible media adapter
- Dockerfile and Procfile
- Static artist artwork and site identity
- Read-only Supabase activation verifier

## Not included
- `.env` and all credentials
- Admin credential file and local session secret
- Local SQLite analytics database/backups
- Local audio files and private cover files
- Migration manifests/reports

## Important
1. Keep this repository **Private**.
2. Never commit `.env`, Supabase database passwords, S3 Access Keys, Secret Access Keys, or `SUNO_ARTIST_SECRET`.
3. Configure production secrets only in the hosting provider's Environment settings.
4. The app expects `DATA_BACKEND=postgres` and `MEDIA_STORAGE=s3` in production.
5. Do not create a public Supabase Storage bucket.
6. The GitHub source package is not itself a live deployment; Render configuration and environment variables still need to be set.

See `DEPLOYMENT-HYBRID.md` and `.env.production.example` for the deployment environment checklist.
