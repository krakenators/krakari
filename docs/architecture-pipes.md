# Family Brain — Extensible Data Pipes, MCP & Per-User Scoping Architecture

> **Status:** Design / North-Star Specification (post-V1 Milestones 1–3)
> **Repos:**
> - Application & Migrations: `D:\Github\family-brain` (`https://github.com/your-org/family-brain`)
> - Cluster Manifests (GitOps): `D:\Github\k3s-homelab` (`https://github.com/your-org/k3s-homelab`)
>
> **Companion Spec:** See [`webui-spec.md`](webui-spec.md) for V1 infrastructure, ontology, and UI foundations.

---

## 1. Design Philosophy

As `family-brain` grows from manual notes and PDFs into a household knowledge hub fed by Google Calendar, Gmail, Google Drive, Paperless-ngx, Home Assistant, and future tools, **four rules keep the system simple and durable**:

1. **Vendor-Agnostic Hub:** `family-brain` core never hardcodes vendor APIs (Google, Home Assistant, Paperless, etc.). It maintains only four universal primitives: **Documents + S3**, **Chunks (pgvector + FTS)**, **Events**, and **Ontology Entities**.
2. **Two Standard Contracts at the Edges:** Every external integration plugs in as either a **Live MCP Server** (pull state / execute actions at chat time) or a **Stateless Ingest Connector** (push durable artifacts into `/api/ingest`).
3. **Single-Glass UI (`brain.example.com`):** Users should not juggle five apps. Chat, Timeline, Library, Directory, and Insights automatically get smarter from every connected pipe without bespoke CRUD screens per domain (e.g. no rigid "Projects" or "Quotes" tables—rely on RAG + LLM + Ontology).
4. **Strict GitOps & Zero-Secret Git:** Every connector, worker, and MCP server is declared in `k3s-homelab`, with all credentials managed in OpenBao and synced via External Secrets Operator (ESO).

---

## 2. Hub-and-Spoke System Architecture

```text
                      ┌─────────────────────────────────────────┐
                      │         Single Glass UI (PWA)           │
                      │           brain.example.com             │
                      │   (Traefik + Forward-Auth / User Pill)  │
                      └────────────────────┬────────────────────┘
                                           │
                      ┌────────────────────▼────────────────────┐
                      │         family-brain Core (Hub)         │
                      │                                         │
                      │  ┌─────────────┐     ┌───────────────┐  │
                      │  │ Agent Loop  │     │ Ingest Queue  │  │
                      │  │ (Gemini +   │     │ (Postgres     │  │
                      │  │ Tool Router)│     │  SKIP LOCKED) │  │
                      │  └──────┬──────┘     └───────┬───────┘  │
                      │         │                    │          │
                      │  ┌──────▼────────────────────▼───────┐  │
                      │  │     Universal Memory Store        │  │
                      │  │  Documents+S3 | Chunks+pgvector   │  │
                      │  │  Events       | Ontology Entities │  │
                      │  └───────────────────────────────────┘  │
                      └─────────┬────────────────────┬──────────┘
                                │                    ▲
          LIVE READ / ACTIONS   │                    │   DURABLE MEMORY PUSH
          (MCP Client Contract) │                    │   (Universal Ingest API)
                                ▼                    │
        ┌────────────────────────────────┐  ┌────────────────────────────────┐
        │    MCP Servers (k3s pods)      │  │   Stateless Sync Connectors    │
        │  • Google Cal & Gmail (Alex)  │  │  • Gmail Label/Filter Sync     │
        │  • Google Cal & Gmail (Sam) │  │  • Google Drive Folder Watcher │
        │  • Shared Family Calendar      │  │  • Paperless-ngx Webhook       │
        │  • Home Assistant (future)     │  │  • Email-to-Brain / Shortcuts  │
        └────────────────────────────────┘  └────────────────────────────────┘
```

### When to Use MCP (Live) vs. Ingest (Stored)

| Source / Use Case | Primary Contract | Why |
| :--- | :--- | :--- |
| **Google Calendar** | **Live MCP** (read + confirmed write) | Schedules change constantly; mirroring 500 recurring events into Postgres creates stale copies and search noise. |
| **Gmail — Ad-hoc lookup** (*"Did Anchor Remodeling reply today?"*) | **Live MCP** (read-only) | Instant live search across recent messages without polluting pgvector with inbox noise. |
| **Gmail — Durable records** (quotes, invoices, vet/doctor summaries, school notices + PDF/photo attachments) | **Selective Sync → `/api/ingest`** | Permanently archives attachments in Garage S3, runs Vision OCR + LLM extraction, links to Ontology entities, and stays searchable even if deleted from Gmail. |
| **Google Drive** (dedicated `Family Brain/` folder) | **Selective Sync → `/api/ingest`** (+ optional Live MCP browse) | Drop any PDF/doc into Drive and it lands in Library + Timeline automatically. |
| **Paperless-ngx** | **Webhook → `/api/ingest`** *(already wired)* | Optional power-user scanner/archive companion that forwards OCR'd PDFs into `family-brain`. |
| **Home Assistant / Tasks / Groceries** | **Live MCP** | Real-time sensor state and quick confirmed actions (*"Add furnace filters to the shopping list"*). |

### 2.1 Unified Conversational Capture & Persistent In-Thread Cards

Rather than splitting the UI into disconnected **`Ask`** threads and ephemeral **`Save Note`** tiles (which disappear on navigation/refresh), **everything happens inside one unified conversational stream (`chat_threads` + `chat_messages`)**:

- **First-class memory write tools alongside search & MCP:** The conversational agent exposes `save_note`, `update_note`, and `offer_quick_replies` directly beside `hybrid_search`, `query_events`, `lookup_entity`, and `get_document` (while legacy `POST /ask` stays strictly read-only for deterministic evaluation).
- **RAG-grounded clarification (generic, zero domain schemas):**
  1. Questions and hypotheticals (*"What if we pick Option 2?"*) are strictly read-only—never saved.
  2. Clear, self-contained facts (*"Changed the furnace filter today"*) call `save_note` immediately with zero extra friction.
  3. Ambiguous updates grounded in existing Family Brain context—e.g., *"We chose the Anchor Remodeling quote"* when the stored PDF proposal has 3 price tiers, or *"Got new tires today"* when the Directory has 2 vehicles—trigger **one concise clarifying question** with 1-tap **Quick Reply Chips** (via `offer_quick_replies`) pulled directly from the matching document/directory plus `"Save note as-is"`.
  4. Once answered, the agent saves one clean, complete record (with `related_document_id` linking back to the referenced proposal/doc).
- **Persistent, live-editable in-thread cards:** Every note or file captured (whether via `save_note`, `update_note`, `Save verbatim`, or file/photo upload via `POST /api/threads/{id}/capture`) is stored in `chat_messages.metadata.captures` and live-hydrated on thread load (`get_thread`). Saved cards never vanish on refresh, remain editable in place inside the thread (either via inline Edit/Delete buttons or by replying *"Actually it was $195"* so the agent calls `update_note`), and stay in sync with **Library** and **Timeline**.
- **Natural bridge to future MCP actions:** One natural utterance later on (*"We picked Anchor Remodeling's Landmark Pro tier for $16,800, install is Jan 15"*) can both save the finalized decision via `save_note` and offer a 1-tap confirmation card to add the install to Google Calendar via MCP.

---

## 3. Contract 1 — Live Tool Layer (Config-Driven MCP Client)

### 3.1 `app/mcp_client.py`
`family-brain` embeds a lightweight, config-driven MCP Client built on the official Python `mcp` SDK (Streamable HTTP transport).

- **Configuration (`MCP_SERVERS_JSON` env / ConfigMap):**
  ```json
  [
    {
      "name": "gcal_family",
      "url": "http://google-mcp-family.family-rag.svc.cluster.local:8080/mcp",
      "scope": "household",
      "owner_user": null,
      "allowed_tools": ["list_events", "get_event", "create_event"],
      "confirm_tools": ["create_event"]
    },
    {
      "name": "google_brett",
      "url": "http://google-mcp-alex.family-rag.svc.cluster.local:8080/mcp",
      "scope": "personal",
      "owner_user": "Alex",
      "allowed_tools": ["list_events", "search_messages", "get_message"],
      "confirm_tools": ["send_email", "create_event"]
    }
  ]
  ```
- **Dynamic Tool Merging:** At chat time, `LLMClient` builds the Gemini tool schema from:
  1. Built-in memory tools (`hybrid_search`, `query_events`, `lookup_entity`, `get_document`).
  2. Live MCP tools discovered from servers visible to `current_user`, namespaced by server (e.g., `gcal_family__list_events`, `google_brett__search_messages`).
- **Compound Reasoning:** A single question like *"Compare our roof quotes and check if Alex and Sam are free Thursday afternoon to meet Kris Wisda"* calls `hybrid_search` (Postgres memory) and `gcal_family__list_events` / `google_brett__list_events` (live MCP) in parallel.
- **SSE Progress Chips:** Live MCP calls emit the same SSE `tool_start` / `tool_done` events already rendered in the UI (e.g., *"Checking Google Calendar…"*, *"Searching Alex's Gmail…"*).

### 3.2 Read vs. Write Safety Rail
- **Read tools** execute automatically inside the agent loop.
- **Mutating (`confirm_tools`) tools** (creating/editing calendar events, sending/drafting emails, controlling smart-home devices) **never execute silently**. Instead, the agent returns a structured **Action Confirmation Card** in chat showing exact parameters, with **Approve** / **Cancel** buttons backed by `POST /api/chat/confirm-action`.

---

## 4. Contract 2 — Durable Memory Layer (Universal Ingest & Queue)

### 4.1 Anti-Noise Gate (Critical for Email & Automated Pipes)
Never firehose 100% of a Gmail inbox into pgvector—marketing promos, shipping alerts, and 2FA codes degrade RAG precision and saturate CPU embeddings.

Automated connectors enforce a **two-stage filter**:
1. **Source-Side Filter (Zero Cost):** Only sync emails matching an explicit Gmail label (e.g., `FamilyBrain`—applied manually or via Gmail filter rules for schools, doctors, vets, HOA, contractors, utilities, receipts) or a specific Drive folder (`Family Brain/`).
2. **Optional LLM Triage Gate (Low Cost):** For broader feeds (e.g., primary inbox scan), run a fast classification prompt (*"Is this a durable household record—receipt, appointment, quote, warranty, school/medical/home notice—worth archiving? yes/no"*) before chunking, OCR, and embedding.

### 4.2 Parent/Child Attachment Unpacking
When an email arrives with PDF or image attachments:
- The email body is ingested as the **parent document** (`source_type='email'`, `external_source='gmail'`, `external_id='<message_id>'`).
- Each meaningful attachment (excluding tiny signature logos `< 15 KB`) is uploaded to Garage S3 and queued as a **child document** with `parent_document_id = <email_doc_id>`, inheriting `doc_date`, `ingested_by`, `visibility`, and `owner_user`.
- In the UI, viewing a roof quote PDF links directly to its parent email (and vice versa).

### 4.3 Durable Postgres Ingest Queue + Dedicated Worker Pod
Today, large file uploads run in an in-memory `threading.Thread(..., daemon=True)` inside the API pod. Before automated connectors drop multi-file batches, move async processing to a **Postgres-backed job queue** (zero extra infrastructure—no Redis/RabbitMQ/Kafka):

- **Fast Accept Path (`family-brain-api`):** Streams file to Garage S3, writes `documents(status='queued')` + an `ingest_jobs` row, and returns immediately (`< 500 ms`).
- **Dedicated Worker (`family-brain-worker`):** Uses the **exact same Docker image** (`ghcr.io/your-org/family-brain:latest`) with entrypoint `python -m app.worker`. Claims jobs with `SELECT ... FOR UPDATE SKIP LOCKED`, processes sequentially (or with bounded concurrency `WORKER_CONCURRENCY=1–2` so `ollama-embed` is never overwhelmed), updates live stage progress, and automatically retries transient failures with exponential backoff.
- **Live Stage Progress in UI:** The worker updates `progress_stage` and `progress_detail` (`extracting` → `ocr (page 2/2)` → `extracting_metadata` → `embedding (16/64)` → `completed`), so the UI card shows real progress instead of a generic spinner.

---

## 5. Database Schema Evolution (`migrations/003_pipes_queue_and_scoping.sql`)

Keep `001_initial_schema.sql` and `002_ontology_and_chat.sql` immutable. Add Alembic revision **`003_pipes_queue_and_scoping`**:

```sql
-- 1. Source identity, parent/child links, superseding, and visibility on documents
ALTER TABLE documents
    ADD COLUMN IF NOT EXISTS external_source        TEXT,
    ADD COLUMN IF NOT EXISTS external_id            TEXT,
    ADD COLUMN IF NOT EXISTS external_url           TEXT,
    ADD COLUMN IF NOT EXISTS parent_document_id     UUID REFERENCES documents(id) ON DELETE SET NULL,
    ADD COLUMN IF NOT EXISTS supersedes_document_id UUID REFERENCES documents(id) ON DELETE SET NULL,
    ADD COLUMN IF NOT EXISTS visibility             TEXT NOT NULL DEFAULT 'household'
        CHECK (visibility IN ('household', 'private')),
    ADD COLUMN IF NOT EXISTS owner_user             TEXT,
    ADD COLUMN IF NOT EXISTS progress_stage         TEXT,
    ADD COLUMN IF NOT EXISTS progress_detail        JSONB NOT NULL DEFAULT '{}'::jsonb;

-- Backfill owner_user from ingested_by for existing records
UPDATE documents SET owner_user = ingested_by WHERE owner_user IS NULL AND ingested_by IS NOT NULL;

CREATE UNIQUE INDEX IF NOT EXISTS idx_documents_external_unique
    ON documents (external_source, external_id)
    WHERE external_source IS NOT NULL AND external_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_documents_parent ON documents (parent_document_id)
    WHERE parent_document_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_documents_visibility_owner ON documents (visibility, owner_user);

-- 2. Durable Postgres job queue (SKIP LOCKED)
CREATE TABLE IF NOT EXISTS ingest_jobs (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    document_id     UUID NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    job_type        TEXT NOT NULL DEFAULT 'process_document',
    status          TEXT NOT NULL DEFAULT 'queued'
        CHECK (status IN ('queued', 'running', 'completed', 'failed', 'dead')),
    priority        INT NOT NULL DEFAULT 10,  -- lower runs first (interactive UI upload = 1, bulk sync = 20)
    attempts        INT NOT NULL DEFAULT 0,
    max_attempts    INT NOT NULL DEFAULT 3,
    run_after       TIMESTAMPTZ NOT NULL DEFAULT now(),
    locked_by       TEXT,
    locked_at       TIMESTAMPTZ,
    last_error      TEXT,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_ingest_jobs_claimable
    ON ingest_jobs (priority ASC, run_after ASC, created_at ASC)
    WHERE status = 'queued';

-- 3. Incremental sync state for stateless connectors (Gmail, Drive, etc.)
CREATE TABLE IF NOT EXISTS sync_cursors (
    connector_name  TEXT NOT NULL,
    owner_user      TEXT NOT NULL DEFAULT 'household',
    cursor_value    TEXT,
    last_synced_at  TIMESTAMPTZ,
    last_status     TEXT NOT NULL DEFAULT 'idle',
    last_error      TEXT,
    stats           JSONB NOT NULL DEFAULT '{}'::jsonb,
    PRIMARY KEY (connector_name, owner_user)
);
```

*Note on priority:* Interactive uploads from `brain.example.com` get `priority = 1`; background sync jobs (e.g., a 50-email Gmail backfill) get `priority = 20`. A user snapping a photo of a receipt never waits behind a batch sync.

---

## 6. Per-User Identity, Credential Scoping & Personalized Relevance

This is the backbone that lets Alex and Sam share one household brain while keeping personal accounts safely isolated and surfacing what matters most to whoever is logged in.

### 6.1 Layer 1 — Real Authentication Boundary (Prerequisite for Private Data)
Today (`app/auth.py`), `get_current_user()` checks `Remote-User` first and falls back to the client-supplied `X-Family-User` profile switcher.

- **Before connecting private Gmail or personal calendars:** Place **Authentik** or **Authelia** forward-auth middleware on the Traefik Ingress for `brain.example.com`, and set `AUTH_REQUIRE_PROXY_HEADER=true` in `family-brain` config so `app/auth.py` trusts **only** the proxy-injected `Remote-User` header (ignoring any spoofed `X-Family-User` header).
- **Zero app rewrite:** Because every API route already resolves identity through `get_current_user()`, locking down auth requires changing only Traefik middleware + ~5 lines in `app/auth.py`.

### 6.2 Layer 2 — Credential Isolation (Per-User MCP & Connector Pods)
For a household of 2–4 users, **pod-level secret isolation** is dramatically safer and simpler than building multi-tenant OAuth token vaults inside `family-brain`:

- **Shared Household Integrations (`scope: "household"`):**
  - Example: `google-mcp-family` (shared family calendar), `paperless`, `home-assistant-mcp`.
  - Secrets live in OpenBao under `secret/family-rag/connectors/family-*`.
  - Accessible to all household members.
- **Personal Integrations (`scope: "personal"`, `owner_user: "Alex" | "Sam"`):**
  - Example: `google-mcp-alex` mounts **only** Kubernetes Secret `google-oauth-alex` (from OpenBao `secret/family-rag/connectors/google-alex`). `google-mcp-sam` mounts **only** `google-oauth-sam`.
  - `family-brain`'s `MCPClientManager` filters available servers strictly by `server.scope == "household" or server.owner_user == current_user`.
  - **Blast-radius guarantee:** Even a prompt injection inside a shared document during Sam's session **cannot** reach Alex's Gmail MCP server, because Alex's tools are not registered in Sam's agent loop and Alex's credentials are never loaded in that context.

#### Practical Note on Google OAuth Refresh Tokens
- **Google Workspace (custom domain):** Set the OAuth Consent Screen to **Internal** → refresh tokens do not expire. Hands-free forever.
- **Personal `@gmail.com` accounts:** Google Cloud projects in **Testing** mode expire OAuth refresh tokens every **7 days**. Three clean options:
  1. **Lightweight 1-Click Reconnect in `brain.example.com`:** A small `/settings/connections` button triggers standard Google OAuth and writes refreshed tokens via OpenBao API (or an encrypted column using a key from OpenBao), alerting in the Insights Strip if a token needs a 2-second refresh.
  2. **App Password + CalDAV/ICS Hybrid:** Use Gmail **IMAP + App Password** (never expires) for selective `FamilyBrain`-label ingestion, and CalDAV / private ICS feed for read-only Calendar sync.
  3. **Verified/Production OAuth** (not usually worth Google's verification overhead for a homelab).

### 6.3 Layer 3 — Memory Visibility (`household` vs. `private`)
Every memory read path (`hybrid_search`, `query_events`, `get_document`, `list_documents`, `list_events`, `get_insights`) applies one consistent SQL visibility predicate:

```sql
WHERE (d.visibility = 'household' OR d.owner_user = %(current_user)s)
```

- **Default visibility rules:**
  - Manual notes/files via `brain.example.com` → `household` (with an optional **`Private` pill** in the `+` composer menu for surprises, personal health notes, or work memos).
  - Gmail `FamilyBrain`-labeled sync → `household`.
  - Personal inbox sync (if ever enabled beyond the shared label) → `private` by default, with a one-tap **"Share with Household"** action in the Source Drawer to promote any document to `household`.
- **Entities (`entities` table):** Core household ontology stays shared (people, pets, cars, home, vendors). Private documents should not leak sensitive details into shared entity `description` / `attributes` during auto-enrichment (`upsert_derived_entities` is skipped or restricted when `visibility = 'private'`).

### 6.4 Layer 4 — Personalized Relevance (Same Household Brain, Tailored View)
When Alex logs in vs. when Sam logs in, both share household memory—but every surface subtly ranks what is **most relevant to the active user** first:

1. **Personalized Insights Strip (`GET /api/insights`):**
   - **Priority 1 — Active User's Immediate Schedule & Reminders:** Upcoming events where `current_user` is in `events.people` (plus live events from `current_user`'s Calendar MCP + shared Family Calendar MCP for the next 48 hours).
   - **Priority 2 — Shared Household Urgent/Upcoming:** Pet vaccines, home maintenance intervals, expiring policies, active vendor quotes.
   - **Priority 3 — Tailored Quick-Ask Chips:** Generated around `current_user`'s recent entities and topics (e.g., *"My calendar this week"*, *"Alex's last doctor visit"*, *"Roof replacement quotes"*).
2. **Context-Aware Chat & Disambiguation:**
   - System prompt already knows `Active user: Alex` (or `Sam`).
   - Ambiguous pronouns (*"my calendar"*, *"my car"*, *"my recent emails"*) resolve cleanly to `current_user`'s personal MCP tools and `current_user`-associated entities first, while still searching shared household records.
   - In `hybrid_search` / `query_events`, apply a small **personal relevance boost** (e.g., `+0.03` tie-breaker when `current_user = ANY(people)` and the query uses first-person pronouns like `"my"` / `"I"`), without ever suppressing higher-scoring shared results.
3. **Default Lenses on Timeline & Library:**
   - Show all visible household + own private records by default, with a 1-tap **`For Me` | `Household` | `Private`** filter pill at the top.

---

## 7. Scaling Compute Independently

Because ingestion is queued in Postgres and adapters are isolated, each bottleneck can scale independently without touching core logic:

| Bottleneck | Current State | Future Scaling Lever |
| :--- | :--- | :--- |
| **API Responsiveness** | API + background threads in 1 pod | Split `family-brain-worker` Deployment (same image) so batch syncs never touch chat/UI latency. |
| **Embedding Throughput** | `ollama-embed` (`nomic-embed-text`, 2 CPU cores, ~8s/chunk) | Fine for 10–50 items/day. For multi-thousand-doc backfills: increase chunk size (`1000 → 1600`), add CPU threads, point `EMBEDDING_BASE_URL` at a Proxmox GPU VM, or swap `EmbeddingClient` to Gemini 768-d embeddings (same `vector(768)` column + 1 re-embed script). |
| **LLM Extraction Quality** | `gemini-3.5-flash` via OpenBao `llm-creds` | Swappable via 1 OpenBao edit. Keep proposals/quotes clearly distinguished from completed work via extraction & ask prompt rules. |
| **Storage Growth** | NAS Garage S3 (`family-docs`) + `k3s-01` 89 GB LVM | All heavy blobs (PDFs, photos, email attachments) live on NAS Garage S3, keeping CNPG Postgres lean and fast. |

---

## 8. Phased Implementation Roadmap

Each phase ships independently, verifies on `brain-staging.example.com` (`scripts/benchmark_100.py --eval-only` = **8/8**), and requires zero throwaway code:

| Phase | Scope | Key Deliverables |
| :--- | :--- | :--- |
| **Phase 0 (Conversational Capture & Polish)** | Unified conversational UX + Persistent cards + Proposal nuance | Drop the split `Ask \| Save Note` wall in favor of one conversational composer; add `save_note`, `update_note`, and `offer_quick_replies` agent tools + `POST /api/documents/{id}/refine` + `POST /api/threads/{id}/capture`; persist & live-hydrate `CaptureResultCard`s inside `chat_messages` with inline note editing; distinguish proposals/quotes from confirmed work in `app/llm.py`. |
| **Phase 1 — Pipe Foundation** | Migration `003` + Durable Queue + Worker + Visibility | `003_pipes_queue_and_scoping`, `app/worker.py`, `family-brain-worker` manifest in `k3s-homelab`, live stage progress on UI cards, `visibility`/`owner_user` SQL enforcement, `Private` pill in composer. |
| **Phase 2 — Auth Gate + Generic MCP Client** | Secure identity + Live Google Calendar & Gmail | Authentik/Authelia forward-auth on Traefik (optional toggle for dev), `app/mcp_client.py`, per-user MCP server scoping, action confirmation cards for write tools, declarative Google MCP pod(s) in `k3s-homelab` (secrets in OpenBao). |
| **Phase 3 — First Automated Ingest Pipe** | Selective Gmail Sync + Attachment Unpacking | Stateless `gmail-sync` CronJob syncing `FamilyBrain`-labeled emails + PDF/image attachments into `/api/ingest` using `external_source`/`external_id`/`parent_document_id` and `sync_cursors`. |
| **Phase 4 — Personalized Home & Connections UI** | Tailored relevance & observability | User-ranked `GET /api/insights` blending Postgres events + live Calendar MCP, `For Me` filter pill, and a lightweight Settings → Connections / Sync Health view. |
| **Phase 5+ — Drop-In Expansion** | Additional pipes | Google Drive folder watcher, Home Assistant MCP, Email-to-Brain forwarder, iOS/Android Shortcuts—each added purely via config/manifests. |
