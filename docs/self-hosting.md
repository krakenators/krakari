# Self-Hosting Krakari

Krakari runs as a single multi-arch container image (`ghcr.io/krakenators/krakari`, `linux/amd64` and `linux/arm64` — Raspberry Pi, Mac Mini, NUC, K3s, or Linux homelab) backed by PostgreSQL 18 + `pgvector` and pluggable local or S3-compatible storage.

---

## 1. 60-Second Start (Docker Compose)

```bash
git clone https://github.com/krakenators/krakari.git
cd krakari
cp .env.example .env
# Edit .env and set POSTGRES_PASSWORD + LLM_API_KEY
docker compose up -d
```

Open `http://localhost:8000` (or your LAN/Tailscale address). Because `AUTH_MODE=builtin` is enabled by default, the **First-Run Setup Wizard** will prompt you to create your household administrator account and password.

---

## 2. Authentication Modes (`AUTH_MODE`)

Krakari enforces **strictly one authentication mode at a time** — there is no silent cross-mode fallback (for example, `AUTH_MODE=cloudflare` rejects `Remote-User` headers, and `AUTH_MODE=proxy` ignores Cloudflare JWTs).

| Mode | Best For | Behavior & Required Env Vars |
| :--- | :--- | :--- |
| **`builtin`** *(default in Compose)* | Standalone self-hosters & friends | First-run admin setup wizard, memory-hard `scrypt` passwords, HttpOnly DB-backed session cookies, login rate-limiting, and same-origin CSRF protection. |
| **`cloudflare`** | Zero-VPN remote access behind Cloudflare Tunnel + Access | Cryptographically verifies the RS256 `Cf-Access-Jwt-Assertion` JWT against your team's JWKS (`https://<team>.cloudflareaccess.com/cdn-cgi/access/certs`), strictly validating signature, `iss`, `aud`, `exp`/`nbf`, and email allowlist.<br>**Env:** `CF_ACCESS_TEAM_DOMAIN`, `CF_ACCESS_AUD`, `CF_ACCESS_EMAIL_MAP`, `AUTH_LOGOUT_URL=https://<app-host>/cdn-cgi/access/logout`. |
| **`proxy`** | Homelabs behind Authelia / Authentik / Tailscale | Trusts `Remote-User` & `Remote-Groups` headers (configurable via `AUTH_PROXY_USER_HEADER` / `AUTH_PROXY_GROUPS_HEADER`), restricted via `AUTH_TRUSTED_PROXIES` CIDR allowlist. |
| **`dev_insecure`** | Local development only | Open profile switcher (`X-Family-User`). **Never** expose outside localhost or an isolated dev network. |

### Cloudflare Tunnel vs. Tailscale Privacy & Hardening Notes

When exposing Krakari over **Cloudflare Tunnel (`cloudflared`) + Cloudflare Access**:
- **Zero open router ports:** `cloudflared` establishes an outbound-only encrypted tunnel from your server to Cloudflare's edge.
- **TLS termination trade-off:** Cloudflare terminates TLS at its edge to run Access/WAF before re-encrypting traffic over the tunnel. If you require strict end-to-end encryption (E2EE) with zero third-party proxy visibility for highly sensitive uploads (e.g., tax returns or medical records), access Krakari over **Tailscale / LAN** (WireGuard E2EE) or wait for **Phase 5B Privacy Shield** (local-only OCR + PII tokenization).
- **Recommended Cloudflare hardening checklist:**
  1. Set `AUTH_MODE=cloudflare` (strictly single-mode; never mix with `Remote-User`).
  2. Enforce **SSL/TLS `Full (Strict)`**, **Minimum TLS `1.3`**, and **Always Use HTTPS**.
  3. Add a **Cache Rule (`Bypass Cache` / `cache = false`)** for your Krakari hostnames so Cloudflare never persists API JSON or private document downloads on edge disks.
  4. Keep Access `session_duration` tight (e.g., `168h` / 7 days) and set `AUTH_LOGOUT_URL=https://<your-domain>/cdn-cgi/access/logout`.
  5. Only create a narrow **Bypass** Access application on `/api/connectors/google/callback` if using 1-Click Google OAuth Connectors (Krakari validates the signed one-time OAuth `state` parameter on callback).

---

## 3. Auto-Bootstrapped Secrets & BYO AI Provider

- **Zero-config internal secrets:** On first boot, Krakari automatically generates and persists the **VAPID P-256 keypair** (for Native PWA Web Push) and **`NOTIFICATION_ACTION_SECRET`** (for HMAC-signed 1-tap digest actions) in `app_settings` if not supplied via environment variables.
- **UI-driven AI routing:** You can switch between Gemini, Anthropic, OpenAI, DeepSeek, OpenRouter, Ollama, or custom OpenAI-compatible endpoints — and optionally assign different models per task (`chat`, `extraction`, `vision_ocr`, `web_search`) — from **Settings → AI Provider** with encrypted write-only API keys stored in Postgres.

---

## 4. Storage Backends (`STORAGE_BACKEND`)

- **`local`** *(default in Compose)*: Stores uploaded PDFs and photos in a shared Docker volume (`/data/blobs`) accessible to both API and worker containers.
- **`s3`**: Uses S3-compatible object storage (Garage, MinIO, Cloudflare R2, AWS S3) with configurable `S3_ADDRESSING_STYLE=path|auto`.
- **`auto`**: Uses S3 if `S3_ACCESS_KEY_ID` + `S3_SECRET_ACCESS_KEY` are set, otherwise falls back to `local`.

---

## 5. Portable Backups & Restores

Export all household database tables + local uploaded files into one `.tar.gz` archive:

```bash
docker compose exec api python -m app.cli backup --output /tmp/krakari-backup.tar.gz
docker compose cp api:/tmp/krakari-backup.tar.gz ./krakari-backup.tar.gz
```

Inspect a backup manifest or restore local blobs:

```bash
python -m app.cli inspect --input ./krakari-backup.tar.gz
python -m app.cli restore-blobs --input ./krakari-backup.tar.gz --dest /data/blobs
```

---

## 6. Health Probes & Pluggable PDF Backends

- **Liveness:** `GET /health/live` (zero DB calls — prevents CrashLoopBackOff during brief DB restarts)
- **Readiness:** `GET /health/ready` (verifies Postgres + storage)
- **Worker heartbeat:** Touches `/tmp/krakari-worker.heartbeat` on every poll loop
- **PDF backend:** Defaults to `PDF_BACKEND=pymupdf` behind `app/pdf_extractors.py` (`PDFExtractor` protocol) with serialized page-by-page extraction to stay memory-safe on CPU-only homelab nodes.
