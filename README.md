# Krakari

Self-hosted, privacy-first household AI hub and knowledge vault backed by **PostgreSQL 18 + `pgvector`**, **FastAPI + SvelteKit 5 PWA**, **Ollama / pluggable embeddings**, and **local or S3-compatible object storage**.

---

## Core Capabilities (`v0.8.1`)

- **Today Briefing & Conversational Chat:** Personalized daily briefing blending open tasks, expiring pantry items, upcoming household events, and live connected calendars — plus hybrid RAG Q&A (`pgvector` + PostgreSQL FTS + structured timeline events + entity dossiers).
- **Unified Smart Capture:** Drop notes, receipts, multi-page PDFs, or grocery circulars into one composer. A Postgres-only `SKIP LOCKED` background worker handles serialized, memory-safe OCR, metadata extraction, deduplication, and live progress updates with zero Redis/Kafka overhead.
- **Kitchen Hub (`domain = 'kitchen'`):** Store circular deal extraction with automatic expiration, **Deals Matching Your Lists & Pantry**, saved recipes (SSRF-safe URL import, cookbook OCR, or web-grounded meal planning), pantry/fridge stock tracking, and auto-linked deal badges on grocery list items.
- **Tasks & Running Lists:** Dedicated top-level **Tasks** (deadlines, checklists, snooze, auto-recurrence) and **Lists** (Groceries, Costco, custom packing/shopping lists with auto-aisle grouping and auto-expiring deal chips).
- **Vault & Context Dossiers:** Unified `/vault` combining household entities (people, pets, vehicles, home systems, vendors), timeline history, documents, and bi-directional `object_links` across every object type.
- **Bring Your Own AI Provider (`LLMRouter`):** Configure Gemini, Anthropic, OpenAI, DeepSeek, OpenRouter, Ollama, or custom OpenAI-compatible endpoints directly from **Settings → AI Provider** with optional per-task routing (`chat`, `extraction`, `vision_ocr`, `web_search`).
- **Configurable Access Circles:** Declarative multi-circle visibility (`private`, `parents`, `admins`, `household`, or custom circles) enforced uniformly at the SQL layer via `AccessScope`.
- **1-Click OAuth Connectors & Native PWA Push:** Encrypted per-user OAuth 2.0 + PKCE connector vault (`user_connectors`), MCP client with confirmation-gated mutations, and auto-bootstrapped VAPID Web Push + ntfy notifications.
- **Strict Single-Mode Authentication (`AUTH_MODE`):** Supports `builtin` (first-run setup wizard + `scrypt` + HttpOnly sessions), `cloudflare` (RS256 `Cf-Access-Jwt-Assertion` JWT verification via Cloudflare Access JWKS), `proxy` (`Remote-User` for Authelia/Authentik/Tailscale), and `dev_insecure` (local dev only) — strictly enforcing one active auth provider at a time.

---

## 60-Second Self-Host (Docker Compose)

Multi-arch images (`linux/amd64` and `linux/arm64`) are published to `ghcr.io/krakenators/krakari`.

```bash
git clone https://github.com/krakenators/krakari.git
cd krakari
cp .env.example .env
# Edit .env and set POSTGRES_PASSWORD + LLM_API_KEY
docker compose up -d
```

Open `http://localhost:8000` — the **First-Run Setup Wizard** (`AUTH_MODE=builtin`) will guide you through creating your household administrator account. See [docs/self-hosting.md](docs/self-hosting.md) for Cloudflare Tunnel/Access, reverse-proxy SSO, S3 storage, and portable backups.

---

## Local Development

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
copy .env.example .env
uvicorn app.main:app --reload
```

Interactive OpenAPI docs are available at `http://localhost:8000/docs`. For the SvelteKit frontend:

```bash
cd frontend
npm ci
npm run dev
```

---

## Repository Layout

```text
krakari/
├── Dockerfile                     # Non-root multi-stage container (SvelteKit SPA + FastAPI)
├── docker-compose.yml             # Single-command self-host stack (Postgres + pgvector + Ollama + API + Worker)
├── .env.example                   # Configuration template (zero secrets)
├── app/
│   ├── main.py                    # FastAPI app factory, security headers, CSRF & lifespan
│   ├── auth.py                    # Strict single-mode auth (`builtin`, `cloudflare`, `proxy`, `dev_insecure`)
│   ├── config.py                  # pydantic-settings configuration
│   ├── db.py                      # psycopg3 connection pool + pgvector registration
│   ├── llm.py / llm_router.py     # Multi-provider LLM client & per-task capability router
│   ├── embeddings.py              # Local Ollama / OpenAI-compatible embedding client
│   ├── storage.py                 # Pluggable BlobStore (`local` volume or S3/Garage/R2/MinIO)
│   ├── pdf_extractors.py          # Serialized, OOM-safe PDF/OCR extraction (`PDFExtractor` protocol)
│   ├── guardrails.py              # Ingest prompt-injection & output secret-leak guardrails
│   ├── security_policies.py       # Stateful tool-call taint & mutation governance engine
│   ├── mcp_client.py              # Streamable HTTP / SSE MCP client with confirmation rails
│   ├── worker.py                  # Postgres SKIP LOCKED async worker & digest scheduler
│   ├── routers/                   # Modular FastAPI route packages (chat, ingest, kitchen, tasks, vault, ...)
│   └── services/                  # Domain services (smart_capture, cloudflare_access, connectors, object_links, ...)
├── frontend/                      # Svelte 5 / SvelteKit mobile-first PWA
├── alembic/                       # Schema migrations (`001`–`011+`)
├── docs/                          # Architecture, self-hosting, security runbook, and roadmap
├── evals/ & security/             # Promptfoo AI red-team suite & OWASP ZAP / Nuclei DAST configs
└── tests/                         # Pytest suite (auth, schema integrity, security guardrails, domain services)
```

---

## Documentation Index

| Document | Purpose |
| :--- | :--- |
| [docs/self-hosting.md](docs/self-hosting.md) | Docker Compose quickstart, strict `AUTH_MODE` options (including Cloudflare Access), storage, and backup/restore CLI |
| [docs/current-architecture.md](docs/current-architecture.md) | Live `v0.8.1` K3s + Cloudflare Tunnel/Access + OpenBao/Terraform topology and request flows |
| [docs/ROADMAP.md](docs/ROADMAP.md) | Prioritized product roadmap (Connectors, `gmail-sync`, Phase 5B Privacy Shield, Deep Research, Health & Finance) |
| [docs/security-runbook.md](docs/security-runbook.md) | Incident response, Cloudflare/OpenBao secret rotation, session revocation, and pod quarantine playbook |
| [docs/security-hardening-roadmap.md](docs/security-hardening-roadmap.md) | S1–S4 shift-left, cluster zero-trust, AI red-teaming, and DAST security architecture |
| [docs/mcp-google-setup.md](docs/mcp-google-setup.md) | Connecting Google Calendar & Gmail (1-Click Platform OAuth Connectors + optional per-user MCP sidecars) |
