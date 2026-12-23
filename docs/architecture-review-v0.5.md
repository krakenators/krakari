# Krakari — Comprehensive Software & Packaging Architecture Review (`v0.5.0`)

> **Date:** 2026-12-12  
> **Status:** Historical Architecture Audit (Sprints A–C remediations shipped in `v0.5`–`v0.8`; see [current-architecture.md](./current-architecture.md) and [ROADMAP.md](./ROADMAP.md) for current state).  
> **Audit Scope:** Full codebase inspection across `krakari` (~12.4k LOC Python backend, Alembic migrations `001`–`005`, Svelte 5 / SvelteKit SPA) and `k3s-homelab/apps/family-rag` across four specialist review lenses: **Backend & DB**, **Frontend & UX**, **Security & Tenancy**, and **Packaging & DevOps**.

---

## Executive Verdict

**The good news: you do NOT need a rewrite.** The core architectural bets—Postgres-only `SKIP LOCKED` queue (zero Redis/Kafka), `documents.domain` isolation, configurable access circles, OpenAI-compatible LLM/embedding clients, and a single-container FastAPI + static SPA—are strong foundations for both personal homelab use and friend/commercial distribution.

**The catch:** Rapid feature velocity through `v0.5.0` introduced:
1. **A handful of real live bugs & security holes** (including a broken recipe re-embed path, unauthenticated endpoints, same-origin file preview XSS, SSRF redirect bypass, and cross-user dedupe leaks) that should be fixed *before* loading passports, taxes, health, or financial records.
2. **An AGPL-3.0 commercial licensing trap** (`pymupdf` / `pymupdf4llm`) that needs a deliberate call early if selling or distributing closed-source builds.
3. **Several structural corners** (5 god-modules, 26+ hand-copied SQL visibility clauses, maxed-out mobile nav, hardcoded `Alex`/`Sam`/`example.com`/Garage S3/Ollama assumptions, and pgvector HNSW recall collapse under multi-domain scale) that will become expensive if `Research`, `Health`, and `Finance` are built on top of them first.

```mermaid
flowchart LR
    A["Sprint A: Hardening & Live Bugs<br/>(Security, XSS/SSRF, adapt_recipe bug,<br/>frontend state fixes)"] --> B["Sprint B: Modular Seams<br/>(AccessScope, ToolRegistry, JobRegistry,<br/>Spaces Nav, Shared UI, HNSW/Indexes)"]
    B --> C["Sprint C: Packaging & Self-Host<br/>(BlobStore local+S3, Built-in Auth + Wizard,<br/>Multi-arch Docker Compose, Backup CLI)"]
    C --> D["Future Workspaces<br/>(Gmail Sync, Deep Research,<br/>Health, Finance, Helm Chart)"]
```

---

## 1. Tier 0 — Fix Now (Live Bugs & Critical Security Holes)

> [!CAUTION]
> Fix these before storing sensitive financial/passport/medical PDFs or sharing access with additional household members (e.g., kids) or friends.

### A. Concrete Live Bugs Found in `v0.5.0`
| Bug | Location | Impact |
| :--- | :--- | :--- |
| **`adapt_recipe` silently never re-embeds** | [`app/services/kitchen.py`](../app/services/kitchen.py#L1610-L1637) | Calls `EmbeddingClient().embed_texts(chunks)` (method does not exist; it's `embed_documents`), swallowed by `except Exception`. Even after fixing the method name, `INSERT INTO chunks` omits `NOT NULL` column `embedding_model`. |
| **MCP `httpx2` import typo drops timeouts** | [`app/mcp_client.py`](../app/mcp_client.py#L377) | `import httpx2` catches `ImportError` silently and drops custom request timeouts on `mcp >= 2.x`. |
| **MCP Approve TOCTOU double-execution** | [`app/services/mcp_actions.py`](../app/services/mcp_actions.py#L131-L208) | Checks `status == 'pending'`, releases DB connection, executes live mutating MCP tool, then updates status. Double-clicking Approve can send an email or create a calendar event twice. Fix with atomic `UPDATE ... SET status = 'executing' WHERE status = 'pending' RETURNING *`. |
| **Nested DB pool checkout deadlock risk** | [`app/services/ingest.py`](../app/services/ingest.py#L607-L608), [`app/worker.py`](../app/worker.py#L127-L151) | Holds a `psycopg` connection open while calling helpers that check out a second connection from `max_size=10`. Also [`app/services/entities.py`](../app/services/entities.py#L391-L456) holds a DB connection open across an Ollama HTTP call. |
| **Frontend state & data-loss bugs** | [`OmniComposer.svelte`](../frontend/src/lib/components/OmniComposer.svelte#L103-L107), [`kitchen/+page.svelte`](../frontend/src/routes/kitchen/+page.svelte#L378-L393), [`user.svelte.ts`](../frontend/src/lib/stores/user.svelte.ts#L83-L104) | (1) `OmniComposer` clears draft/attachment *before* `onSubmit` resolves (network error loses user's note/photo) and `/share` refills cleared text in an `$effect` loop; (2) `kitchen` double-fetches on mount & fires un-debounced requests per keystroke; (3) `switchUser()` leaves private docs open in `SourceDrawer`; (4) 3 components use `$derived(() => ...)` instead of `$derived.by(...)` (`MessageBubble`, `ActionConfirmCard`, `ListsPanel`). |

### B. Critical Security & Privacy Holes
1. **Unauthenticated Endpoints Bypassing `AUTH_REQUIRE_PROXY_HEADER=true`:**
   - `GET/POST /people`, `PATCH/DELETE /events/{id}`, `POST /api/documents/{id}/derive-entities`, and all 6 `/api/entities*` endpoints in [`app/main.py`](../app/main.py#L203-L787) omit `Depends(get_user_context)`.
   - `POST /api/documents/{id}/derive-entities` ([`app/services/ingest.py`](../app/services/ingest.py#L1570-L1653)) has **no visibility check** and bypasses the privacy guardrail—running LLM extraction on a `private`/`finance` doc UUID leaks its facts into the global `entities` directory.
   - `POST /api/webhooks/paperless` ([`app/main.py`](../app/main.py#L721-L732)) is **fail-open** when `PAPERLESS_WEBHOOK_SECRET` is unset (its default) and interpolates unvalidated `paperless_id` into URLs.
2. **Same-Origin Stored XSS via Inline File Previews & External URLs:**
   - `GET /documents/{id}/file` ([`app/main.py`](../app/main.py#L384-L445)) serves uploaded files `inline` using uploader-controlled `mime_type` (including `text/html` / `image/svg+xml`) without `X-Content-Type-Options: nosniff` or `Content-Security-Policy: default-src 'none'; sandbox`. Fix: restrict `inline` strictly to `{application/pdf, image/jpeg, image/png, image/webp, image/gif, text/plain}` and force `attachment` for all else.
   - Unvalidated `<a href={doc.external_url}>` / `paperless_url` in [`SourceDrawer.svelte`](../frontend/src/lib/components/SourceDrawer.svelte#L388-L430) and [`kitchen/+page.svelte`](../frontend/src/routes/kitchen/+page.svelte#L1086) allow `javascript:` links.
   - [`markdown.ts`](../frontend/src/lib/utils/markdown.ts#L9-L12) uses default `DOMPurify.sanitize()` without forbidding `<form>`/`<input>`/external `<img>` tracking/exfiltration pixels.
3. **Private Data Leakage Paths:**
   - **Global dedupe oracle:** `_lookup_existing_by_hash` / `_lookup_existing_by_external` ([`app/services/ingest.py`](../app/services/ingest.py#L256-L315)) ignore `visibility`/`owner_user`—uploading a duplicate of someone else's `private` document returns its private title, summary, and events.
   - **Shared thread hydration leak:** `_hydrate_thread_captures` ([`app/services/chat.py`](../app/services/chat.py#L168-L350)) fetches `documents`, `tasks`, and `mcp_pending_actions` by ID without visibility/owner filtering; `update_thread`/`delete_thread` also let any member edit or delete someone else's shared thread.
   - **Header spoofing & deactivated accounts:** In `local` mode, sending `Remote-User` + `Remote-Groups: admins` elevates to admin ([`app/auth.py`](../app/auth.py#L59-L67)); deactivated members (`active = false`) aren't rejected with `403` ([`app/services/household.py`](../app/services/household.py#L100-L136)); `POST /ingest/note` & `/ingest/file` allow spoofing `owner_user`/`ingested_by`.
   - **Write = Read on shared records & unenforced `domain_policies`:** Any reader of a `household` or `parents` record can delete it or widen its `visibility`, and `household_settings.domain_policies` (e.g., `finance -> parents`) is never enforced on read or write.
4. **SSRF Redirect Bypass & Memory DoS in Recipe Importer:**
   - [`app/services/kitchen.py`](../app/services/kitchen.py#L809-L831) validates the initial host, then line `1226` uses `follow_redirects=True`—any public URL redirecting to `192.0.2.20:3900` or cluster services bypasses SSRF protection. Also misses Tailscale/CGNAT (`100.64.0.0/10`—check `ip_obj.is_global`) and reads unbounded response bodies into RAM.
   - File uploads ([`app/main.py`](../app/main.py#L251-L260)) have no `MAX_UPLOAD_BYTES` limit.
5. **MCP Safety Rails Tightening:**
   - Flip `MCPServerConfig.requires_confirmation` ([`app/mcp_client.py`](../app/mcp_client.py#L152-L160)) from a mutating-prefix *denylist* to **default-confirm** (allowlist read-only tools/prefixes), so tools like `homeassistant_call_service` or `unlock_door` never run silently.
   - Force-overwrite `locked_args` (`user_google_email`) instead of only filling when omitted ([`app/mcp_client.py`](../app/mcp_client.py#L713-L716)), so prompt injection cannot pivot accounts.

---

## 2. Tier 1 — Architectural Corners to Fix *Before* Adding Research, Health & Finance

### A. Backend Modularity & Extension Registries
Five files currently hold **60% of the entire backend** (7,444 / 12,397 LOC):
- `kitchen.py` (1,739L), `ingest.py` (1,653L), `main.py` (1,511L), `chat.py` (1,389L), `llm.py` (1,152L).
- Adding Research, Health, and Finance into `chat.py`'s 410-line `if/elif` tool dispatcher, `llm.py`'s static `CAPTURE_TOOLS`, and `worker.py`'s `if job_type` branch will make maintenance painful fast.

**Clean target architecture:**
1. **Split `main.py` into domain routers** (`app/routers/{documents,events,search,chat,entities,tasks,kitchen,household,mcp}.py`), split `kitchen.py` into `lists.py`, `pantry.py`, `recipes.py`, and move raw SQL out of route handlers.
2. **Centralize ACL in `AccessScope` (`app/security.py`):** Replace all **26+ hand-copied SQL visibility predicates** across 7 files with one shared helper that enforces both `visibility` circles AND `domain_policies`, plus distinct `can_read` vs `can_mutate_or_delete` semantics.
3. **Plugin `ToolRegistry` & `JobRegistry`:** Each domain registers its own LLM tools, prompt snippet, and worker job handlers instead of editing `llm.py`, `chat.py`, and `worker.py` every time a feature lands.

### B. Database & Vector Scaling Corners
- **pgvector HNSW filtered-search recall collapse:** All domains share one HNSW index on `chunks`. Once **Research** (50k chunks) or **Recipes** outnumbers **Household** (2k chunks), `WHERE d.domain = 'household'` post-filtering will exhaust HNSW candidates and drop accuracy. Enable **`SET LOCAL hnsw.iterative_scan = relaxed_order;`** (built into pgvector 0.8!) and add partial/domain-scoped indexes.
- **Missing domain & visibility isolation on `entities` and `chat_threads`:** Add `domain` + `visibility` + `owner_user` to `entities` (so Research/Finance entities never pollute the Household Directory or leak to kids) and `domain`/`workspace_id` to `chat_threads`.
- **Global `UNIQUE` constraints break private isolation:** Scope `documents.content_hash`, `(external_source, external_id)`, and `lists.slug` so two users can privately save the same PDF or create a private list with the same slug.
- **Missing indexes & defeated GIN indexes:** Add index on `events(document_id)` (currently full-scans on every document open/hydration!), `tasks(entities)`, `tasks(status, snoozed_until)`, and replace `EXISTS (SELECT 1 FROM unnest(...) WHERE lower(...) = lower(%s))` with GIN-usable operators.
- **Health & Finance must NOT live in `chunks`/`events`:** When building Phase 6A/6B, use dedicated relational/time-series tables (`health_observations`, `finance_accounts`, `finance_transactions` with `NUMERIC(14,2)`) linked back via `source_document_id` so SQL aggregations stay exact and never bloat HNSW.

### C. Frontend Navigation & Component Scaling
- **Mobile bottom bar is maxed out (`grid-cols-5`):** [`+layout.svelte`](../frontend/src/routes/+layout.svelte#L41-L47) already evicted **Timeline** and **Settings** into the chat-history drawer. Adding `Research`, `Health`, and `Finance` requires moving to **4 core tabs + a "Spaces" drawer/sheet** (housing Kitchen, Library, Directory, Timeline, Settings, and future workspaces), and turning the mobile local profile pills into a compact avatar menu so 3+ family members don't overflow.
- **Desktop Sidebar grouping:** Group [`Sidebar.svelte`](../frontend/src/lib/components/Sidebar.svelte#L79-L87) into collapsible **Core** (Home, Tasks & Lists, Timeline), **Spaces** (Kitchen, Library, Directory + future Research/Health/Finance), and footer **Settings**, preserving vertical room for chat threads.
- **Extract shared UI primitives:** Unify the 5 duplicate toast implementations, 5 duplicate `circleOptions` filters, 4 drifted category lists, duplicated `/` vs `/chat/[id]` streaming controllers, and add accessible `<Drawer>` / `<Modal>` / `<ConfirmDialog>` with `Escape` handling and confirmation on destructive deletes (thread/member/task).
- **Performance & client lifecycle:** Cache `LLMClient`/`EmbeddingClient`/`S3Storage` as singletons (eliminating per-request `boto3`/TCP churn), TTL-cache `household_members` (eliminating 2 DB queries per HTTP request), pause pollers when `document.hidden`, and throttle streaming Markdown re-parses with `requestAnimationFrame`.

---

## 3. Tier 2 — Packaging & Distribution Seams (Friends + Commercial Readiness)

> [!WARNING]
> **Commercial Distribution License Blocker:** `pymupdf` and `pymupdf4llm` ([`pyproject.toml`](../pyproject.toml#L16-L17)) are **AGPL-3.0**. If selling or distributing Krakari closed-source, either purchase an Artifex commercial license or swap to MIT/Apache PDF tools (`pypdf` + `pdfplumber` / `pypdfium2`). Deciding this early avoids rewriting PDF extraction later.

### The 7 Packaging Seams Needed for 1-Command `docker compose up` & Helm

| # | Seam | Current Blocker | Clean Solution |
| :-: | :--- | :--- | :--- |
| **1** | **De-Hardcode Identity & Homelab** | `migrations/004:70-74` seeds `alex`/`sam` into every new DB; `config.py`, `user.svelte.ts`, `client.ts`, `DevBanner.svelte`, `settings/+page.svelte`, and `ingest.py` hardcode `Alex`, `Sam`, `brain-staging.example.com`, `Garage S3`, `k3s-homelab`, `costco`/`home-depot`. | Remove personal rows from migrations/defaults; drive initial household via `HOUSEHOLD_CONFIG_FILE` or **First-Run Setup Wizard** (`needs_setup: true` when `household_members` is empty); replace blank `"RELEVANT NOW"` on 0-record installs with an onboarding checklist. |
| **2** | **`BlobStore` (`local` + `s3`)** | Without S3/Garage creds, uploaded PDFs/photos are silently discarded and the async worker queue is bypassed ([`app/services/ingest.py`](../app/services/ingest.py#L1231-L1241)). | Introduce `BlobStore` interface with `LocalFilesystemStore` (`STORAGE_BACKEND=local`, shared Docker volume) alongside `S3BlobStore` (configurable `S3_ADDRESSING_STYLE=path|auto`). Zero MinIO/Garage needed for friends! |
| **3** | **Portable Auth (`AUTH_MODE`)** | Only `local` (zero auth) or `proxy` (requires Authelia/Authentik + Traefik). No `AUTH_TRUSTED_PROXIES` CIDR check; no CSRF middleware. | Support `AUTH_MODE=builtin\|proxy\|dev_insecure`: `builtin` adds Argon2id passwords + HttpOnly DB sessions + login rate limit + first-run admin setup; `proxy` adds configurable header names + `AUTH_TRUSTED_PROXIES` CIDR enforcement; add `Origin`/CSRF check + security headers middleware. |
| **4** | **Migration & DB Portability** | `001` omits `CREATE EXTENSION vector, pg_trgm` (crashes vanilla Postgres); API + Worker `initContainers` race on `alembic upgrade head` with no advisory lock. | Add idempotent extension creation, wrap `alembic/env.py` in `pg_advisory_lock(hashtext('family_brain_alembic'))`, load `get_settings()` in `env.py`, and test migrations against a real `pgvector/pgvector` container in CI. |
| **5** | **Embedding & Model Flexibility** | `EmbeddingClient.dimensions` is dead code ([`app/embeddings.py`](../app/embeddings.py#L12)); `EMBEDDING_USE_NOMIC_PREFIXES` defaults `True`; Ollama has no auto-pull; embedder outage = HTTP 500. | Pass `dimensions=768` for OpenAI/Gemini Matryoshka models (lets low-RAM Pi users skip Ollama completely!), auto-detect Nomic prefixes, add Ollama auto-pull init step in Compose/Helm, add FTS-only fallback when embedder is down, and track LLM `usage` tokens for cost visibility. |
| **6** | **Container, Multi-Arch & Probes** | `Dockerfile` runs as `root`, lacks `.dockerignore` & `HEALTHCHECK`, installs pip *after* `COPY app/`; CI builds `amd64` only (no Raspberry Pi / Mac Mini `arm64`) and has no lockfile or `ruff`; K8s `livenessProbe` hits DB `/health` (CrashLoop risk during Postgres blip) while worker has no probe and 30s grace period. | Add `.dockerignore`, non-root `appuser`, `HEALTHCHECK`, `uv.lock`/pinned deps, `linux/amd64,linux/arm64` builds + PR Docker build check + `ruff`, split `/health/live` vs `/health/ready` + `/api/system/status`, add worker heartbeat + `terminationGracePeriodSeconds: 180`. |
| **7** | **Real PWA & Portable Backup CLI** | No `service-worker.ts` (so Android `share_target` `/share` and offline grocery checklists don't work); iOS Safari auto-zooms `< 16px` inputs; backups are CNPG-only and omit S3 blobs. | Add `src/service-worker.ts` + fix `manifest.webmanifest` + 16px mobile inputs; ship first-class `docker-compose.yml` + `python -m app.cli backup/restore` (DB + blobs tarball with manifest) + parameterized Helm chart (`charts/krakari/`). |

---

## 4. Recommended 3-Sprint Hardening Plan

Rather than stopping all feature work for a month, the highest-leverage architecture & packaging work fits into **3 tight, independently shippable PR batches** before Phase 3 (`gmail-sync`) and Phase 5+ (`Research`, `Health`, `Finance`):

1. **Sprint A — Security, Live Bugs & Reliability (Highest ROI, ~1–2 PRs):**
   - Fix `adapt_recipe` re-embedding bug, `mcp_client.py` `httpx` typo & `locked_args` & default-confirm rail, `approve_pending_action` atomic lock, SSRF redirect validation, `MAX_UPLOAD_BYTES`.
   - Lock down all unauthenticated endpoints (`/people`, `/events/{id}`, `/entities*`, `/derive-entities`, fail-closed `/webhooks/paperless`), fix file preview inline XSS + `safeExternalUrl` + tighter `DOMPurify`, fix dedupe & shared-thread hydration leaks, fix `auth.py` proxy spoofing & deactivated member bypass.
   - Fix the 6 frontend state bugs (`OmniComposer` draft loss & `/share` loop, `kitchen` double-fetch & debounce, `switchUser` drawer leak, `$derived.by`, SSE truncation handling).
2. **Sprint B — Modularity & Multi-Workspace Foundation (~2 PRs):**
   - Introduce `AccessScope` (enforcing `domain_policies`), `ToolRegistry`, `JobRegistry`, split `main.py` & `kitchen.py`, singleton AI/storage clients, TTL-cached household config, nested `get_conn()` fixes, `hnsw.iterative_scan`, and missing DB indexes (`events(document_id)`).
   - Upgrade Desktop Sidebar & Mobile "Spaces" navigation + shared `<ToastHost>` / `<Drawer>` / `<ConfirmDialog>` + real PWA `service-worker.ts` + iOS 16px input fix.
3. **Sprint C — Self-Host Packaging & Ops (`v0.6.0` / `v1.0` Milestone):**
   - `BlobStore` (`local` + `s3`), `AUTH_MODE=builtin|proxy|dev_insecure` + First-Run Setup Wizard, de-hardcode `Alex`/`Sam`/`example.com`, migration advisory lock + `CREATE EXTENSION` + real Postgres CI job, hardened multi-arch `Dockerfile`, `docker-compose.yml`, and `backup`/`restore` CLI (plus AGPL `pymupdf` decision if targeting commercial distribution).
