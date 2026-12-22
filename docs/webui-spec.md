# Family Brain — Web UI, Household Ontology & Chat History Specification

> **Purpose:** Build-ready handoff specification for the next implementation session.
> **Repos:**
> - Application & Migrations: `D:\Github\family-brain` (`https://github.com/your-org/family-brain`)
> - Cluster Manifests: `D:\Github\k3s-homelab` (`https://github.com/your-org/k3s-homelab`)

---

## 1. Existing Live Environment (Already Deployed & Verified)

Do **not** re-provision these unless explicitly requested—they are already live on `k3s-01` (`192.0.2.10`, Ubuntu 26.04 LTS, 8 GB RAM, k3s `v1.37.2`):

| Component | Endpoint / Resource | Notes |
| :--- | :--- | :--- |
| **PostgreSQL 18.7 + `pgvector 0.8.7` + `pg_trgm`** | CNPG `family-pg-rw.family-rag.svc.cluster.local:5432` | Two DBs: `family_brain` (**prod**, clean) and `family_brain_dev` (**dev**, 100 benchmark docs / 103 events). |
| **Local CPU Embeddings** | `http://ollama-embed.family-rag.svc.cluster.local:11434/v1` | `nomic-embed-text` (`768`-d, `search_document:` / `search_query:` prefixes, `5m` idle auto-unload). |
| **Reasoning / Extraction LLM** | OpenAI-compatible via OpenBao `secret/family-rag/llm` | Currently Paid Gemini **`gemini-3.5-flash`** (`https://generativelanguage.googleapis.com/v1beta/openai/`). Swappable to future Proxmox GPU VM via 1 OpenBao edit. |
| **Object Storage (NAS Garage S3)** | `http://192.0.2.20:3900` (bucket `family-docs`) | Isolated via `S3_PREFIX=prod` (`prod/uploads/...`) and `S3_PREFIX=dev` (`dev/uploads/...`). |
| **Secrets Pipeline** | OpenBao (`openbao.example.com`) → ESO (`openbao-backend`) | Syncs `garage-backup-creds`, `garage-app-creds`, `ghcr-pull-secret`, `llm-creds`. Zero plaintext secrets in Git. |
| **Prod / Dev Ingresses** | `http://brain.example.com` (prod) / `http://brain-staging.example.com` (dev) | Traefik Ingress on `192.0.2.10`. CloudBeaver DB UI at `http://db.example.com`. |
| **CI/CD** | `.github/workflows/docker.yml` | Runs `pytest` and builds/pushes private `ghcr.io/your-org/family-brain:latest`. |
| **Regression Benchmark** | `scripts/benchmark_100.py --eval-only` | Currently scores **8/8 (100%)** against `brain-staging.example.com`. Must stay **8/8** after backend changes. |

---

## 2. Product Goals & User Experience

### 2.1 Primary Users & Devices
* **Household:** **Alex** (`Alex Demo`, `your-org`), **Sam** (`Nushi`, `Nushii`, `Aunty Sam`), plus pets **Buddy** (`Buddy Sugar`, `Buddy Demo`, `Mapley`) and **Veer** (`Vedu`, `Veedu`).
* **Primary form factor:** **Mobile-first PWA** (installable via *"Add to Home Screen"* on iOS/Android) that also feels clean and spacious on desktop browsers.
* **Tone & Aesthetic:** Warm, calm, consumer-grade personal notebook/assistant (closer to Gemini / Apple Notes / Notion than an admin panel). Light & dark mode support.
* **Environment Safety:** When `APP_ENV=dev` (`brain-staging.example.com`), render a persistent, unmistakable **`DEV ENVIRONMENT`** ribbon at the top so real family data is never accidentally entered into dev.

### 2.2 Identity & Future-Proof Auth Boundary
* **V1 (LAN / VPN only):** Lightweight profile switcher (`Alex` / `Sam`) stored in `localStorage` and sent on every API request via header `X-Family-User: Alex`.
* **Auth-Ready Architecture:** Centralize user resolution in a single FastAPI dependency (`app/auth.py` → `get_current_user()`). Every user-scoped table stores `owner_user` (or `owner_entity_id`) cleanly so adding real authentication later (Authelia/Authentik `Remote-User` proxy header, passkeys, or PIN/JWT login) requires updating **only `app/auth.py` and the login modal**—no DB migration or UI rewrite.

---

## 3. Core Screens & Navigation

### 3.1 Navigation Model
* **Mobile:** Clean top header (hamburger menu for **Chat History Drawer**, app title + `DEV` badge if dev, **Profile Switcher** pill `Alex | Sam`) + sticky bottom nav bar with 4 tabs:
  1. **Home** *(Insights + Unified Ask/Capture)*
  2. **Timeline** *(Structured Family Events)*
  3. **Library** *(All Documents & Files)*
  4. **Directory** *(Household Ontology / Entities)*
* **Desktop:** Collapsible left sidebar (like ChatGPT / Gemini) showing **+ New Chat**, **Active User's Chat History** (filtered by `Alex` or `Sam`, with an optional *"Show Household"* toggle), and quick links to **Timeline**, **Library**, and **Directory**.

### 3.2 Home Screen: Insights + Unified Omni-Composer (Day 1 Core)
When opening the app (or starting a **New Chat**), the screen has two focused zones:

1. **"Relevant Now" Insights Strip** *(compact, dismissible/collapsible cards)*
   * Surfaces timely items from Postgres without the user even asking:
     * **Upcoming / Expiring Soon:** e.g., vaccine expirations, passport renewals, recurring maintenance intervals parsed from `events` or `entities.attributes` (e.g., *"Buddy's rabies vaccine expires May 2028"*, *"Furnace filter last changed May 2026 — 6 mo interval"*).
     * **Recent Activity:** 2–3 most recent household events/captures (e.g., last vet/doctor visit or home maintenance).
     * **Quick Ask Chips:** Tappable starter prompts tailored to household entities (e.g., *"Alex's last doctor visit"*, *"Buddy's vet history"*, *"2026 car maintenance"*).
   * Backed by `GET /api/insights` so insight rules can grow iteratively without changing the frontend layout.

2. **Unified Omni-Composer (Chat + Capture in One Input)**
   * Single clean input bar pinned to the bottom (ChatGPT/Gemini feel) with an inline **Mode Toggle**:
     * **`Ask`** *(default)* — Sends message to the active chat thread, runs tool-calling RAG, streams/renders Markdown reply with **clickable source cards** (title, date, document preview drawer, **Download Original File** via proxied `/api/documents/{id}/file`), and a collapsible **"Search trace"** toggle showing which DB tools were used.
     * **`Save Note`** — Ingests the typed text (and/or attached file) directly into Postgres + Garage, shows a rich **post-save extraction card** inline (extracted title, linked entities, and dated `events[]`) with quick **Edit / Delete** buttons so typos or misread dates can be fixed on the spot.
   * **Extensible Gemini-Style `+` Button Menu:**
     * Clicking `+` on the left of the composer opens a clean popover/sheet of modular **Composer Actions & Steering Pills**.
     * Selected pills appear as removable chips right above the text input and are passed alongside the request (`tuning` JSON payload) to steer LLM behavior!
     * **V1 Built-In `+` Actions:**
       1. **Attach File** — Upload `.pdf`, `.txt`, `.eml` *(camera / photo `image/*` hook ready for Phase 2 Vision OCR)*.
       2. **Focus Entity** — Scope search or capture to specific household entities (`Alex`, `Sam`, `Buddy`, `Veer`, `2022 Subaru Outback`, etc. loaded dynamically from `/api/entities`).
       3. **Focus Category** — Bias search/capture toward `Medical`, `Pet / Vet`, `Home`, `Car`, `Finance`, or `Travel`.
       4. **Response Style / Steering** — e.g., *Concise Summary*, *Timeline View*, *Exact Quotes & Costs Only*, or *Deep Search (more tool rounds)*.
       5. **Set Date** *(in `Save Note` mode)* — Explicit date picker override for back-dated notes/receipts.
     * **Extensibility Contract:** Frontend defines a typed `ComposerAction` registry (`frontend/src/lib/composer/registry.ts`) so future capabilities (Voice Dictation, Receipt Vision Scan, Compare Prices, Local-Only / Private Mode) plug in as self-contained modules without rewriting the composer.

### 3.3 Saved Chat History (ChatGPT / Gemini Style)
* Every `Ask` conversation is persisted in Postgres (`chat_threads` + `chat_messages`) associated with the active user (`Alex` or `Sam`).
* **Per-user filtering:** Switching profile from `Alex` → `Sam` immediately filters the sidebar thread list to Sam's conversations (with an optional toggle to view shared/household threads).
* Threads auto-generate a short title from the first question, support **rename**, **delete**, and **multi-turn follow-up context** (sending recent thread messages + persisted `tuning_context` pills to `/ask`).

### 3.4 Secondary Tabs (Clean, Lightweight V1 Views)
* **Timeline (`Events`):** Reverse-chronological event cards filterable by **Entity** chips (`All`, `Alex`, `Sam`, `Buddy`, `Veer`, `Subaru`, ...) and **Category**; inline **Edit** (`PATCH /api/events/{id}`) and **Delete** (`DELETE /api/events/{id}`); tapping an event opens its source document drawer.
* **Library (`Documents`):** Searchable/filterable archive of notes & uploaded files (backed by `/api/documents` + `/api/search`), full raw text view, **Download Original File**, and **Edit / Delete** (cascades chunks/events + deletes object from Garage S3).
* **Directory (`Household Ontology`):** Grouped cards for **People**, **Pets**, **Vehicles**, **Home & Assets**, **Providers**, and **Policies/Places**. Lets Alex & Sam view/add/edit `canonical_name`, `aliases`, `description`, `attributes` (key/value standing facts like birthdays, microchips, VIN, furnace filter size, vet phone), and toggle `is_core`.

---

## 4. Database Schema Evolution (`migrations/002_ontology_and_chat.sql`)

Keep migration `001_initial_schema.sql` immutable. Add **Alembic revision `002_ontology_and_chat`**:

### 4.1 Household Ontology: `entities` Table (Generalizes `people`)
```sql
CREATE TABLE IF NOT EXISTS entities (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    entity_type     TEXT NOT NULL CHECK (
                        entity_type IN ('person', 'pet', 'vehicle', 'asset', 'provider', 'place', 'policy', 'concept')
                    ),
    canonical_name  TEXT NOT NULL UNIQUE,
    aliases         TEXT[] NOT NULL DEFAULT '{}',
    description     TEXT,
    attributes      JSONB NOT NULL DEFAULT '{}'::jsonb,
    is_core         BOOLEAN NOT NULL DEFAULT false,
    embedding       vector(768),
    embedding_model TEXT,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_entities_type          ON entities (entity_type);
CREATE INDEX IF NOT EXISTS idx_entities_core          ON entities (is_core) WHERE is_core = true;
CREATE INDEX IF NOT EXISTS idx_entities_aliases_gin   ON entities USING GIN (aliases);
CREATE INDEX IF NOT EXISTS idx_entities_attrs_gin     ON entities USING GIN (attributes);
CREATE INDEX IF NOT EXISTS idx_entities_name_trgm     ON entities USING GIN (canonical_name gin_trgm_ops);
CREATE INDEX IF NOT EXISTS idx_entities_embedding_hnsw
    ON entities USING hnsw (embedding vector_cosine_ops)
    WITH (m = 16, ef_construction = 64);
```
* **Data Migration in `002`:** Migrate all existing rows from `people` into `entities` (`entity_type = CASE WHEN lower(relationship) = 'pet' THEN 'pet' ELSE 'person' END`, `is_core = true`, moving `birth_date` and `notes` into `attributes` JSONB and `relationship` into `description`). Keep `people` as a compatibility read/write layer or migrate `/people` endpoints to proxy `entities` so nothing breaks.
* **Enriching Documents & Events:** Add `entities TEXT[] NOT NULL DEFAULT '{}'` (GIN-indexed) on `documents` and `events` (backfilling from `people`) so non-person entities like `"2022 Subaru Outback"` or `"Carrier Furnace"` link cleanly alongside people/pets!
* **New LLM Tool (`lookup_entity`):** Add a 4th tool in `app/llm.py` — `lookup_entity(query, entity_type?)` — that runs hybrid name/alias/trigram + `embedding` search over `entities`, returning `canonical_name`, `aliases`, `description`, and `attributes` (standing facts like microchips, phone numbers, birthdays, filter specs).
* **Prompt Efficiency:** Only pass `is_core = true` entities into the ingestion prompt so prompt token count stays tiny as the directory grows; all other entities remain searchable via `lookup_entity`.

### 4.2 Per-User Saved Chat History: `chat_threads` & `chat_messages`
```sql
CREATE TABLE IF NOT EXISTS chat_threads (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    owner_user      TEXT NOT NULL,               -- e.g. 'Alex' or 'Sam' (auth-ready user identifier)
    title           TEXT NOT NULL DEFAULT 'New Chat',
    tuning_context  JSONB NOT NULL DEFAULT '{}'::jsonb, -- active '+' steering pills for this thread
    is_shared       BOOLEAN NOT NULL DEFAULT false,
    archived        BOOLEAN NOT NULL DEFAULT false,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_chat_threads_owner_updated
    ON chat_threads (owner_user, updated_at DESC)
    WHERE archived = false;

CREATE TABLE IF NOT EXISTS chat_messages (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    thread_id       UUID NOT NULL REFERENCES chat_threads(id) ON DELETE CASCADE,
    role            TEXT NOT NULL CHECK (role IN ('user', 'assistant', 'system')),
    content         TEXT NOT NULL,
    sources         JSONB NOT NULL DEFAULT '[]'::jsonb,
    tool_calls      JSONB NOT NULL DEFAULT '[]'::jsonb,
    metadata        JSONB NOT NULL DEFAULT '{}'::jsonb, -- e.g. tuning pills used on this turn or linked capture doc_id
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_chat_messages_thread_created
    ON chat_messages (thread_id, created_at ASC);
```

---

## 5. Backend API Additions (FastAPI)

Keep all existing endpoints working (or mount cleanly under `/api/*` with root aliases so `benchmark_100.py` continues passing 8/8!). Add:

| Endpoint | Purpose |
| :--- | :--- |
| `GET /api/config` | Returns `{ app_env, profiles: ["Alex", "Sam"], embedding_model, llm_model, s3_configured, features: { vision_ocr: false } }` |
| `GET /api/insights` | Returns timely insight cards (`upcoming`, `recent_events`, `suggested_prompts`) for the Home screen |
| `GET/POST /api/entities`, `PATCH/DELETE /api/entities/{id}` | Full CRUD for Household Ontology (re-embeds `canonical_name + description + aliases` on save via Ollama) |
| `GET/POST /api/threads`, `GET/PATCH/DELETE /api/threads/{id}` | List/create/rename/delete chat threads filtered by `get_current_user()` (`X-Family-User`) |
| `POST /api/threads/{id}/messages` | Sends a user question + optional `tuning` payload (`focus_entities`, `focus_category`, `style`), loads recent thread messages for multi-turn context, runs tool-calling RAG (with `lookup_entity`, `query_events`, `hybrid_search`, `get_document`), persists both user & assistant messages, auto-titles new threads, and returns the assistant message + sources |
| `GET /api/documents/{id}/file` | **Proxied S3 download:** streams the file from Garage (`family-docs`) through FastAPI with proper `Content-Type` / `Content-Disposition` (avoids exposing NAS `:3900` directly to phones/VPN clients) |
| `PATCH/DELETE /api/documents/{id}` | Edit document metadata/title/people/entities, or delete document (cascades DB chunks/events + removes Garage S3 object) |
| `PATCH/DELETE /api/events/{id}` | Edit extracted event date/title/category/provider/people (re-embeds event if title/details changed) or delete false-positive events |

---

## 6. Frontend Architecture (SvelteKit)

### 6.1 Stack & Single-Container Packaging
* **Framework:** **SvelteKit 2 + Svelte 5** (TypeScript) + **Tailwind CSS v4** + `@sveltejs/adapter-static` (SPA mode, `fallback: 'index.html'`).
* **Single-Container Build (Zero extra k3s pods or CORS rules):**
  * Update `D:\Github\family-brain\Dockerfile` to a 2-stage build:
    1. `node:22-slim`: `npm ci && npm run build` inside `frontend/` → outputs `frontend/build/`.
    2. `python:3.12-slim`: installs Python deps, copies `app/`, `alembic/`, `migrations/`, and copies `frontend/build/` → `/app/static/`.
  * FastAPI mounts API routes under `/api/*` (preserving existing `/health`, `/ask`, `/ingest/*`, `/search`, `/people`, `/documents`, `/events` routes for CLI/benchmark compatibility) and serves `/app/static/index.html` as SPA fallback for browser routes (`/`, `/timeline`, `/library`, `/directory`, `/chat/*`).
* **CI/CD Update (`.github/workflows/docker.yml`):** Add a frontend check job (`npm ci && npm run check && npm run build`) alongside `pytest` before building/pushing `ghcr.io/your-org/family-brain:latest`.
* **k3s Env Var Addition (`k3s-homelab`):** Add `APP_ENV: "prod"` in `apps/family-rag/api.yaml` and `APP_ENV: "dev"` in `apps/family-rag/dev-env.yaml`.

### 6.2 Proposed `frontend/` Directory Layout
```text
family-brain/
└── frontend/
    ├── package.json
    ├── svelte.config.js               # adapter-static with fallback: 'index.html'
    ├── vite.config.ts                 # dev proxy /api -> http://localhost:8000
    ├── static/
    │   ├── manifest.webmanifest       # PWA metadata ("Family Brain")
    │   └── icons/                     # App icons (192x192, 512x512)
    └── src/
        ├── app.html
        ├── app.css                    # Tailwind + calm light/dark theme tokens
        ├── lib/
        │   ├── api/client.ts          # Typed fetch wrapper attaching X-Family-User
        │   ├── stores/user.svelte.ts  # Active profile (Alex/Sam) + app_env
        │   ├── composer/
        │   │   ├── registry.ts        # Extensible '+' button action/pill definitions
        │   │   └── types.ts
        │   └── components/
        │       ├── DevBanner.svelte
        │       ├── Sidebar.svelte     # Per-user Chat History + New Chat
        │       ├── InsightsStrip.svelte
        │       ├── OmniComposer.svelte # Unified Ask/Save Note + '+' menu + chips
        │       ├── MessageBubble.svelte # Markdown + SourceCards + SearchTrace
        │       ├── SourceDrawer.svelte  # Preview doc + Download original file
        │       └── CaptureResultCard.svelte # Post-save extracted events + quick edit
        └── routes/
            ├── +layout.svelte         # App shell, sidebar/bottom-nav, profile switcher
            ├── +page.svelte           # Home (Insights + active/new Chat & Capture)
            ├── chat/[id]/+page.svelte # Saved chat thread view
            ├── timeline/+page.svelte  # Filterable Events feed + edit/delete
            ├── library/+page.svelte   # Documents browser + search + edit/delete
            └── directory/+page.svelte # Household Ontology (entities) CRUD
```

---

## 7. Phased Implementation Plan & Acceptance Criteria

### Milestone 1: Backend Foundation (`002` Migration + Ontology + Chat Persistence)
* [ ] Create Alembic migration `002_ontology_and_chat.sql` (`entities`, `chat_threads`, `chat_messages`, `documents.entities`, `events.entities`, migrating existing `people` rows).
* [ ] Add `app/auth.py` (`get_current_user` via `X-Family-User`), `lookup_entity` RAG tool, multi-turn thread chat endpoint, `GET /api/insights`, proxied `GET /api/documents/{id}/file`, and edit/delete endpoints for documents, events, and entities.
* [ ] Verify `pytest` passes + `scripts/benchmark_100.py --eval-only` still scores **8/8** on `brain-staging.example.com`.

### Milestone 2: SvelteKit PWA Core (Home, Insights, Omni-Composer `+`, Saved Chat History)
* [ ] Scaffold `frontend/` with SvelteKit 2 + Svelte 5 + Tailwind + `adapter-static` + PWA manifest.
* [ ] Implement responsive shell (`DEV` banner, profile switcher `Alex | Sam`, Chat History sidebar/drawer filtered by active user).
* [ ] Implement Home screen: **Relevant Now Insights Strip** + **Unified Ask / Save Note Omni-Composer** with the extensible **`+` button menu** (file upload, entity focus, category focus, response style, note date) and inline Markdown + Source Cards + Post-Save Extraction Card.
* [ ] Update `Dockerfile` (2-stage Node + Python) and `.github/workflows/docker.yml`.

### Milestone 3: Timeline, Library & Directory Views + Deploy to `dev` → `prod`
* [ ] Build `/timeline` (entity/category filters + inline edit/delete), `/library` (search + doc viewer + proxied file download + delete), and `/directory` (Household Ontology CRUD grouped by type).
* [ ] Deploy to **`brain-staging.example.com`** first (`APP_ENV=dev`), test on mobile & desktop against the 100-item benchmark dataset (including proxied PDF download from Garage!), then promote to **`brain.example.com`** (`APP_ENV=prod`).

### Deferred to Phase 2+ (Hooks Ready, Not Blocking Day 1)
* **Vision OCR for Photos & Scanned PDFs:** Plug into `+ → Attach Photo` using `gemini-3.5-flash` vision (or future local vision model on Proxmox GPU VM).
* **Mobile Voice Dictation:** Plug into composer via Web Speech API or Whisper container.
* **Email Forwarding Ingestion (IMAP):** Background worker feeding the same `ingest_content()` pipeline.
* **Full Auth Upgrade:** Swap `app/auth.py` to Authelia/Authentik header or passkey/PIN login.
* **Offsite Encrypted Backups:** Nightly `rclone crypt` sync on NAS (Garage → Backblaze B2 / Cloudflare R2).
