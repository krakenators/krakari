# Self-Hosting Family Brain (Docker Compose Quickstart)

Family Brain runs as a single multi-arch container image (`linux/amd64` and `linux/arm64` — Raspberry Pi, Mac Mini, NUC, or Linux homelab) backed by PostgreSQL + `pgvector` and local file storage (no S3/MinIO or external SSO proxy required).

## 1. 60-Second Start

```bash
git clone https://github.com/your-org/family-brain.git
cd family-brain
cp .env.example .env
# Edit .env and set POSTGRES_PASSWORD + LLM_API_KEY
docker compose up -d
```

Open `http://localhost:8000` (or your LAN/Tailscale address). Because `AUTH_MODE=builtin` is enabled by default, the **First-Run Setup Wizard** will prompt you to create your household administrator account and password.

## 2. Authentication Modes (`AUTH_MODE`)

| Mode | Best For | Behavior |
| :--- | :--- | :--- |
| **`builtin`** *(default in Compose)* | Friends & standalone self-hosters | First-run admin setup wizard, memory-hard `scrypt` passwords, HttpOnly DB-backed session cookies, login rate-limiting, and same-origin CSRF protection. |
| **`proxy`** | Homelabs behind Authelia / Authentik / Tailscale | Trusts `Remote-User` & `Remote-Groups` headers (configurable via `AUTH_PROXY_USER_HEADER` / `AUTH_PROXY_GROUPS_HEADER`), with optional `AUTH_TRUSTED_PROXIES` CIDR allowlist. |
| **`dev_insecure`** | Local development only | Open LAN profile switcher (`X-Family-User`). Never expose outside localhost/trusted dev LAN. |

## 3. Storage Backends (`STORAGE_BACKEND`)

- **`local`** *(default in Compose)*: Stores uploaded PDFs and photos in a shared Docker volume (`/data/blobs`) accessible to both API and worker containers.
- **`s3`**: Uses S3-compatible object storage (Garage, MinIO, Cloudflare R2, AWS S3) with configurable `S3_ADDRESSING_STYLE=path|auto`.
- **`auto`**: Uses S3 if `S3_ACCESS_KEY_ID` + `S3_SECRET_ACCESS_KEY` are set, otherwise falls back to `local`.

## 4. Portable Backups & Restores

Export all household database tables + local uploaded files into one `.tar.gz` archive:

```bash
docker compose exec api python -m app.cli backup --output /tmp/family-brain-backup.tar.gz
docker compose cp api:/tmp/family-brain-backup.tar.gz ./family-brain-backup.tar.gz
```

Inspect a backup manifest or restore local blobs:

```bash
python -m app.cli inspect --input ./family-brain-backup.tar.gz
python -m app.cli restore-blobs --input ./family-brain-backup.tar.gz --dest /data/blobs
```

## 5. Health Probes & Pluggable PDF Backends

- **Liveness:** `GET /health/live` (zero DB calls — prevents CrashLoopBackOff during brief DB restarts)
- **Readiness:** `GET /health/ready` (verifies Postgres + storage)
- **Worker heartbeat:** Touches `/tmp/family-brain-worker.heartbeat` on every poll loop
- **PDF backend:** Defaults to `PDF_BACKEND=pymupdf` behind `app/pdf_extractors.py` (`PDFExtractor` protocol) so alternate parsers can be registered and swapped cleanly.
