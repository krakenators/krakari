# Krakari — Living Roadmap & TODOs

> **Source of Truth** for planned milestones, small polish tasks, and long-term vision.
> Companion docs: [security-hardening-roadmap.md](./security-hardening-roadmap.md) · [architecture-review-v0.5.md](./architecture-review-v0.5.md) · [current-architecture.md](./current-architecture.md) · [self-hosting.md](./self-hosting.md) · [architecture-pipes.md](./architecture-pipes.md) · [mcp-google-setup.md](./mcp-google-setup.md) · [webui-spec.md](./webui-spec.md)

---

## Core Architectural Principles — Domain Isolation & Configurable Household Circles

### 1. Domain Isolation
To keep daily chat fast and household facts completely uncluttered as new capabilities land, Krakari separates worlds using **`documents.domain`** + purpose-built SQL tables:
- `household` *(default)* — Home, vehicles, pets, medical visits, warranties, vendors, quotes, tasks
- `kitchen` — Recipes (`domain='kitchen'`), fast SQL `lists` (Groceries/Costco), and `pantry_items` (Pantry/Fridge/Backstock/Expirations)
- `research` — Sandboxed deep research buyer's guides & decision logs
- `health` *(long-term, isolated)* — Garmin / Google Health metrics, labs & long-term studies (configurable: `private`, `parents`, or `household`)
- `finance` *(long-term, isolated)* — Monthly Monarch Money, RightCapital, and Altruist snapshots (default locked to `parents`)

### 2. Configurable Access Circles & Permissions (Self-Host / Multi-Family Ready)
Instead of hardcoding two users or a binary `private`/`household` split, access control is driven by a **declarative Household Config** (stored in DB/config and mapped seamlessly from Authelia `Remote-Groups` or local mode):
- **Groups / Circles:** e.g. `admins`, `parents`, `household` — extensible to any family structure (`kids`, `grandparents`, `roommates`, `caregivers`) with zero code changes
- **Generalized `visibility` scope:** `private` (owner only) | `<circle>` (e.g., `parents`, `admins`) | `household` (everyone) enforced uniformly via one indexed SQL predicate:
  `visibility = 'household' OR owner_user = current_user OR visibility = ANY(user_groups)`
- **Domain Access Policies:** Each domain defines default visibility and allowed circles (e.g., `finance` restricted to `parents` so kids never even see the tab; `kitchen` open to `household`)

---

## Release & Git Workflow
- **Feature branches → Pull Requests → `main`:** All changes develop on feature branches (`feat/...`, `fix/...`, `chore/...`) gated by CI (`pytest`, `svelte-check`, `vite build`, Gitleaks, Semgrep, CodeQL, OSV-Scanner) on PRs.
- **Dev continuous deploy (`:dev`):** Merges to `main` publish `ghcr.io/krakenators/krakari:dev`.
- **Immutable Prod Releases (`vX.Y.Z`):** Tagging `main` (e.g., `v0.8.1`) publishes immutable multi-arch `ghcr.io/krakenators/krakari:v0.8.1` + Trivy SBOM + a GitHub Release; prod `k3s-homelab/apps/family-rag/api.yaml` pins explicitly to that tag.

---

### Cross-Cutting Track — Security Hardening, AI Red-Teaming & Observability *(Full Spec: [security-hardening-roadmap.md](./security-hardening-roadmap.md))*
- [x] **Phase S1 — Shift-Left & Supply Chain (Pre-Commit & CI):**
  - [x] Add **Gitleaks** pre-commit hook & PR secret-scanning gate across `krakari` and `k3s-homelab`
  - [x] Add **Semgrep OSS** (`p/python`, `p/fastapi`, `p/typescript`, `p/owasp-top-ten` + custom Krakari rules verifying route auth & safe `{@html}`) and **GitHub CodeQL**
  - [x] Commit deterministic dependency lockfile + **OSV-Scanner** CVE/slopsquatting gate + **Trivy** container image scan & CycloneDX SBOM on releases
- [x] **Phase S2 — Cluster Hardening & Observability:**
  - [x] Add **Checkov** IaC scanning on `Dockerfile`, `docker-compose.yml`, and `k3s-homelab/apps/family-rag/`
  - [x] Deploy **Kyverno** Restricted Pod Security admission policies + namespace `NetworkPolicy` micro-segmentation in `k3s-homelab`
  - [x] Deploy **Falco** (eBPF) + **Falcosidekick** runtime threat monitoring on K3s nodes
  - [x] Add structured JSON logs + cluster-internal Prometheus `/metrics` (HTTP latency, worker queue depth, LLM token/USD cost, MCP latency, FTS-fallback & auth-failure counters) + Grafana dashboard
- [x] **Phase S3 — AI Product Security & Red-Teaming:**
  - [x] Build **Promptfoo** adversarial red-team & tenancy eval suite (indirect prompt injection in PDFs/emails/recipes, cross-circle leakage, MCP `locked_args` tampering)
  - [x] Schedule weekly **Garak** vulnerability probes against `brain-dev` (and gate `LLM_MODEL` upgrades on it)
  - [x] Add pluggable runtime **LLM Guard** scanner (`app/guardrails.py`: ingest-time prompt-injection flagging + output secret/system-prompt leak scanning)
- [x] **Phase S4 — Continuous DAST & Agent Governance:**
  - [x] Run scheduled **OWASP ZAP** (OpenAPI-driven) + **Nuclei** DAST scans against staging `https://brain-staging.example.com`
  - [x] Add stateful **Invariant** tool-call policy engine in `ToolRegistry`/`MCPClientManager` (taint propagation from `private`/`finance` reads to outbound MCP/shared writes, per-turn mutation caps, audit log)
  - [x] Wire unified security alerting (`ntfy`/Alertmanager) + write `docs/security-runbook.md`

### Cross-Cutting Track — Agent Harness Engine & Memory Hygiene *(H1–H2)*
> **Goal:** Strengthen Krakari's core household agentic harness — faster multi-tool execution, higher provider cache hit rates, regression-tested tool routing, and long-horizon memory accuracy across years of family data.

- [ ] **Phase H1 — Harness Speed, Prompt Caching & Behavioral Evals *(Quick Wins before Phase 5)*:**
  - [x] **Parallel Read-Only Tool Execution (`app/llm.py`):** Run concurrent read-only tool calls within a turn in parallel while keeping mutating tools sequential so Phase S4 `AgentPolicyEngine` taint ordering stays deterministic *(live on `:dev`)*
  - [x] **Prompt-Cache-Friendly Prefix Layout & Deterministic Tool Order (`app/llm.py`, `app/services/chat.py`):** Keep static instructions and deterministically ordered tool schemas at the leading prefix and place dynamic per-turn context (date, active user/circles, connected accounts) at the tail to maximize KV-cache hit rates across `LLMRouter` providers *(live on `:dev`)*
  - [x] **Actionable Tool Errors ("ACI") & Compact Payloads:** Return structured recovery hints on empty results or ID mismatches (e.g., matching task IDs/titles or suggested search terms) and bound noisy tool outputs to eliminate wasted retry rounds as connectors scale *(live on `:dev`)*
  - [ ] **Household Golden Behavioral Eval Suite *(Sibling to Phase S3 `ai-security-evals.yml`)*:** Maintain a 25–30 case anonymized behavioral eval verifying tool selection, circle-visibility enforcement, and non-hallucination on missing records so `LLM_MODEL` swaps and prompt edits can be validated automatically
- [ ] **Phase H2 — Long-Horizon Memory Hygiene & Proactive Triggers *(Enables Phase 3 Scale & Phase 5/6)*:**
  - [x] **Fact & Record Superseding (`supersedes` via `object_links` / `superseded_by`):** Explicit superseding with anti-over-superseding guards (caller-visible & same-domain checks, no narrower-visibility hiding, cycle detection, 1-click undo), `supersede_document` & `include_superseded` chat tools, and Source Drawer banner/restore UI so hybrid RAG stops retrieving stale revisions alongside current truth *(live on `:dev`)*
  - [ ] **Rolling Long-Thread Compaction (`app/services/chat.py`):** Replace fixed `prior_messages[-10:]` slicing with a rolling pinned summary of older turns so long planning, Deep Research (Phase 5), and Health/Finance (Phase 6) threads retain early context
  - [ ] **Proactive Event → Approval-Card Loop *(Paired with Phase 3 `domain_events` Outbox)*:** Route automated pipe triggers (e.g., school permission slips, travel confirmations, or bills landing in shared Gmail) into confirmation-gated `ActionConfirmCard` proposals for 1-tap family approval

---

## Up Next (Prioritized Phases)

### Phase 2D — Generic MCP Client & Live Google Integrations *(Foundation Ready)*
- [x] Build generic `MCPClientManager` (`app/mcp_client.py`) supporting Streamable HTTP & SSE MCP servers with automatic tool discovery, schema sanitization, and short-TTL caching
- [x] Enforce strict per-user & circle MCP scoping (`household` / `personal` / `circle`) using Authelia's verified `Remote-User` + `Remote-Groups`
- [x] Add persistent `mcp_pending_actions` (migration `005`) + inline **Approve & Run / Cancel** confirmation cards (`ActionConfirmCard.svelte`) in chat before executing any mutating MCP tool
- [x] Add **Settings → Live Connections (MCP)** health & tool discovery UI + live Calendar hook in Home Daily Briefing
- [x] Prepare declarative per-user Google Calendar & Gmail MCP manifests (`k3s-homelab/apps/family-rag/google-mcp.yaml` + `mcp-config.yaml`) and setup guide (`docs/mcp-google-setup.md`)
- [x] Populate Google Cloud OAuth Client ID/Secret once at the platform level and wire Google Calendar & Gmail through the **1-Click Connectors** flow below (superseding manual per-user secret/sidecar setup)

### Phase 2E — Zero-Friction Connectors & Auto-Bootstrapped Secrets *(Product-Grade Onboarding)*
> **Goal:** Eliminate manual secret/password copy-pasting (OpenBao edits, Gmail App Passwords, manual VAPID keygen) by separating **platform-level config** (done once by the operator or auto-bootstrapped) from **1-click per-user Connectors** (Anthropic Connectors pattern: OAuth 2.0 + encrypted Postgres token vault + MCP/sync bridge).

- [x] **Auto-Bootstrapped Instance Secrets (`app_settings` table):**
  - Automatically generate and persist the **VAPID P-256 keypair** (Native PWA Push) and **`NOTIFICATION_ACTION_SECRET`** (HMAC one-tap digest buttons) in Postgres on first startup whenever not supplied via env/OpenBao
  - Enables out-of-the-box Native PWA Push + one-tap notification actions on homelab and self-hosted installs with zero manual keygen
- [x] **Encrypted Per-User Connector Vault (`user_connectors` table):**
  - Store per-user OAuth tokens (`user_id`, `provider`, `status`, `scopes`, `encrypted_tokens`, `expires_at`, `account_email`) encrypted at rest (`Fernet` / AES-GCM) using a single master `APP_ENCRYPTION_KEY`
  - Automatic background token refresh + clean revocation/disconnect
- [x] **Generic OAuth 2.0 + PKCE Connector Framework & Settings UI:**
  - Backend routes: `GET /api/connectors`, `GET /api/connectors/{provider}/connect`, `GET /api/connectors/{provider}/callback`, `POST /api/connectors/{provider}/test`, `DELETE /api/connectors/{provider}`
  - **Settings → Connected Accounts (Connectors)** card with 1-click **Connect / Test / Disconnect** buttons and live status pills (`Connected · alex@...`)
- [x] **First Connector — Google (Calendar + Gmail) & Chat/Briefing Bridge:**
  - Register a single platform Google OAuth App (Client ID/Secret configured once, not per user)
  - Inject the signed-in user's fresh OAuth token at runtime into live **Today's Briefing** + **Daily Digest** Calendar events, read-only Calendar/Gmail chat tools, and confirmation-gated `create_calendar_event` / `create_gmail_draft` actions — zero Gmail App Passwords
- [x] **Automated Cloudflare Connectivity, Terraform Bootstrap & Hardened Zero-Double-Login Auth (Phase 2E Part 2 — live in `v0.8.1`):**
  - **Terraform Bootstrap (`k3s-homelab/terraform/` — Cloudflare v5 + OpenBao + Random):** Idempotently generates internal root keys in OpenBao (`PII_VAULT_KEY`, `PII_HMAC_KEY`), provisions an HA **Cloudflare Tunnel** (`cloudflared` pulling `TUNNEL_TOKEN` via ESO, isolated by `NetworkPolicy` to API `:8000` only), proxied DNS, **Cloudflare Access** policies (7-day `168h` sessions + narrow **Bypass ONLY on `/api/connectors/google/callback`**), **TLS 1.3 `Full (Strict)` + Always Use HTTPS**, and an edge **Cache Bypass** ruleset (`cache = false`)
  - **Strict Single-Mode Auth (`AUTH_MODE=cloudflare`):** Cryptographically verifies Cloudflare Access's RS256 `Cf-Access-Jwt-Assertion` JWT via team JWKS (validating signature, `iss`, `aud`, `exp`/`nbf`, and `CF_ACCESS_EMAIL_MAP` allowlist) with strict single-auth-mode enforcement (zero cross-mode fallback to `Remote-User`) alongside `builtin` and `proxy` modes for self-hoster portability
- [x] **Connector Sync Metadata, 3-State Setup Wizard & Shared Household Accounts (Migrations `013`–`014`, live in `v0.10.0`):**
  - Extended `user_connectors` with `config` JSONB (label/sender filters, polling cadence, target visibility), `sync_cursor` JSONB (`history_id`, `last_synced_at`, `last_error`), and `scope`/`label` for **Admin-managed Shared Household Google Accounts** (circle-scoped Calendar & Gmail with `prompt=select_account consent` reusing `/api/connectors/google/callback`, all tokens Fernet-encrypted in Postgres with zero OpenBao access from app pods)
  - Upgraded Settings → Connectors to a 3-state wizard (`Unconfigured` → `Scoped Policy` → `Active & Healthy`) with Policy editor, manual **"Sync Now"**, and read-only shared-account visibility; added Admin `/admin` management for shared household accounts
- [ ] **Future Connectors on the Same Pattern:** Microsoft 365 / Outlook, Apple iCloud (CalDAV), Notion, Todoist, Home Assistant

### Phase 3 — Pluggable Ingest Pipes (`gmail-sync` + Google Calendar) & Event Fan-Out
- [x] **First Automated Pipe — Gmail (`gmail.readonly` + History ID, live in `v0.10.0`):**
  - Incremental worker sync (`process_due_connector_syncs`) across personal and enabled shared household connectors using Gmail `history.list` with persisted `history_id` cursor (never re-scans the full inbox)
  - **Deterministic pre-filter before any LLM/OCR:** drops bulk newsletters (`List-Unsubscribe` / `CATEGORY_PROMOTIONS`) and already-ingested `external_id = gmail:<msg_id>`, populates `external_url` with `authuser`-scoped Gmail thread links, and passes content through Phase 5B Privacy Shield
- [x] **Live Google Calendar (`calendar.readonly`) & Plain-Text In-App Email Viewer (`v0.10.0`):** Rides on personal + shared Google OAuth connectors to populate upcoming household events on the **Today** briefing card, answer schedule/Gmail queries in Chat (with optional `account` selector), and open related emails in a mobile-friendly **plain-text-only** in-app drawer (`Cache-Control: no-store`, zero HTML/iframe surface)
- [ ] **Lightweight Postgres Event Fan-Out (`domain_events` Outbox + Subscriber Registry):** Postgres-backed `domain_events` outbox + worker subscriber registry (`capture.received`, `document.ingested`, `deal.imported`) so new modules and **Phase H2** proactive approval-card triggers can tap into pipeline events with ACID guarantees, backpressure, and `0 MiB` extra broker infrastructure (no Kafka overhead)

### Phase 4 — Personalized Daily Briefing, Interactive Action Pills & Notifications
- [x] **Conversational Personalized Daily Briefing** tailored to whoever is signed in (*"Hey Sam, here's what's on your calendar today, your open tasks, and make sure you eat the raspberries in the fridge before they spoil!"*):
  - Blends **live Calendar (personal + shared Google)** + **assigned/household `tasks`** + **expiring `pantry_items` (fridge/freezer)** + **upcoming household `events`**
  - Embeds **1-tap interactive action pills** directly on briefing items (e.g., **`I finished it`**, **`Finished + Groceries`**, **`Snooze`**, and **in-app Email Reader**) that mutate Postgres state or inspect live email immediately
- [x] Build pluggable notification & daily digest delivery engine (`008_notifications_and_prefs`, `app/services/notifications.py`, `app/routers/notifications.py`, 60s worker scheduler, Settings UI, unified Home Briefing landing page, and self-hosted `ntfy.example.com`) supporting **ntfy**, **Native PWA Web Push (VAPID)**, and **HTML Email** with HMAC-signed 1-tap action links *(live in prod `v0.7.0`)*
- [x] Zero-config Native PWA Web Push via auto-bootstrapped VAPID keys (Phase 2E, Migration `009`) — default push experience with zero external mail accounts *(live in prod `v0.8.0`)*
- [ ] *(Optional — if HTML email digests are desired)* Replace personal Gmail App Password SMTP with a scoped, send-only platform email option: **Amazon SES** on `example.com` (Route 53 DKIM/SPF, sandbox mode for verified family recipients) and/or a lightweight **Resend HTTPS API** sender (port `443`, no outbound SMTP `587` required)
- [x] Add first-person relevance boost in `hybrid_search` / `query_events` (*"my calendar"*, *"my car"*, *"my doctor"*) *(live on `:dev`)*
- [x] Add 1-tap `All` | `For Me` | `Household` | `Private` lens pills on Vault Timeline & Documents *(live on `:dev`)*
- [x] Add lightweight **Settings & Admin → Connections & Sync Health** views (connector status, policy config, last sync cursor, test/sync-now)

### Phase 4B — Kitchen Deals, Circulars & Deal-Driven Meal Planning (`domain = 'kitchen'`)
> **Goal:** Let household members upload weekly grocery circulars, Costco coupon books, or store promo emails to drive weekly meal planning and deal alerts — strictly isolated in the `kitchen` domain with automatic expiration so expired sales never clutter main household records or Timeline.

- [x] **Auto-Expiring Deals Vault (`kitchen_deals` table + `domain = 'kitchen'`):**
  - Upload circular PDFs/photos (or ingest via main chat Destination picker / auto-detection) → single-pass multimodal LLM extracts structured deals (`store`, `item_name`, `sale_price`, `unit`, `discount_notes`, `valid_from`, `valid_until`)
  - Automatically hide/prune expired deals after `valid_until` so main household RAG & Timeline stay 100% uncluttered
- [x] **Smart "Match My List & Pantry" Deal Alerts:**
  - When a circular finishes processing, automatically cross-check extracted deals against active **Shopping Lists** (`Groceries`, `Costco`, etc.) and **`low` / `out` Pantry items**
  - Send a concise notification (`ntfy` / Native PWA Push) highlighting matching deals deep-linking to `/kitchen?tab=deals`
- [x] **1-Tap "Plan Meals From This Week's Deals" (in `/kitchen` & Chat):**
  - Cross-references **Active Store Deals** + **Expiring Fridge/Pantry items** + **Saved Family Recipes** + optional **Gemini Web Recipe Grounding** (with 1-tap **"Save to Recipes"**) to propose a weekly dinner plan
  - 1-tap button adds missing ingredients straight to `Groceries` / `Costco` with store & sale price noted on each list item

### Phase 4C — Mobile-First Family Hub, Context Dossiers & Generalized `object_links`
- [x] **Generalized Bi-Directional Internal Links (`011_object_links`, `app/services/object_links.py`, `/api/links`):**
  - Typed live links across `list_item`, `kitchen_deal`, `recipe`, `entity`, `task`, `document`, and `event` with circle-visibility enforcement
  - **Auto-expiring deal chips:** `on_sale_via` links on shopping list items automatically disappear after `kitchen_deals.valid_until` passes, eliminating stale sale notes
- [x] **Rich Interactive Cards, Verified Web Links & Mobile Bottom Sheets (`BottomSheet.svelte`, `ObjectPreviewSheet.svelte`, `MealPlanCard.svelte`):**
  - Unified `MealPlanCard` in both Chat (`MessageBubble`) and Kitchen with verified clickable web recipe URLs, 1-tap **`+ Save to Recipes`** pill, and 1-tap **`+ Add Missing to Groceries`** creating live deal/recipe links
  - Mobile-native Bottom Sheets replacing cramped side drawers on phones (including a 1-tap **`Groceries`** sheet inside Kitchen & Today, and in-place link previews)
- [x] **Unified `Vault` (`/vault`), Context Dossiers (`/vault/entity/[id]`) & Streamlined 4-Tab Mobile Hub:**
  - Consolidated `Contexts` (Entities), `Timeline`, and `Documents` into `/vault` with full Context Dossiers (pinned vital facts, open tasks, linked shopping items, history/PDFs, and context-scoped Q&A)
  - Streamlined mobile bottom nav to 4 core surfaces (`Today`, `Action`, `Vault`, `Kitchen`), added `Quick Context Strip` on `Today`, and replaced tall mobile non-chat composers with a compact 1-row `Ask or Capture` pill opening a Bottom Sheet composer

### Phase 5 — Deep Research Workspace *(Sandboxed Async Research & Decision Log)*
- [ ] **Research Queue & Workspace UI:** Queue long-running research topics (house projects, tools, appliances, gear) with live progress in the existing top-bar Activity Pill and a dedicated Research Workspace thread for follow-up Q&A
- [ ] **Sandboxed Ephemeral Runner (`k3s` `Job` / Micro-container):**
  - Runs each queued research job in an isolated, ephemeral container (e.g., Gemini CLI or grounded multi-step researcher with internet access) that scales to **0 MiB idle** when done
  - Network-isolated from CNPG Postgres, OpenBao, and private household data; communicates back only via a scoped per-job callback token
- [ ] **Structured Buyer's Guide Output:** Standardized verifiable Markdown reports covering:
  - Tiered picks (**Budget** / **Best Bang for the Buck** / **Buy-It-For-Life**) with live prices & verifiable review/rating citations
  - **"Cheap vs. Expensive" breakdown** — exact engineering/spec differences that matter vs. marketing fluff, plus red flags to watch out for
  - Compatibility check against existing household gear/entities (e.g., existing battery platforms, room dimensions, past vendor notes)
- [ ] **Decision Lifecycle & First-Class Searchability:** Track `researching` → `reviewing` → `decided` with a 1-tap **"Record Decision"** outcome banner; ingest the final report + decision into Krakari's hybrid RAG index so normal search instantly surfaces the outcome and reasoning months later

### Phase 5B — Privacy Shield: Local-First OCR & Reversible PII Tokenization *(Pre-Req for Health & Finance)*
*Goal: Sensitive documents (tax forms, bank statements, medical records, IDs) never send raw files or plaintext PII (SSNs, EINs, account/routing numbers, DOBs) across external LLM API boundaries.*
- [ ] **Isolated `pii_vault` Store & Key Management (Zero OpenBao Runtime Coupling):**
  - Provision a dedicated `pii_vault` Postgres database (or isolated schema with a least-privilege DB role) and an `entity_tokens` table (`token_placeholder`, `ciphertext`, `hmac_hash`, `entity_type`, `domain`, `expires_at` TTL) so Postgres never stores plaintext PII in the vault
  - Encrypt/HMAC in Python using dedicated `PII_VAULT_KEY` (AES-GCM/Fernet) + `PII_HMAC_KEY` (deterministic HMAC-SHA256 for consistent placeholder reuse across a document/thread), auto-seeded once via Terraform → OpenBao → ESO K8s Secret (`pii-vault-creds`), with a zero-config fallback for self-hosters; zero OpenBao credentials or runtime access from app pods
- [ ] **Local-First CPU Extraction Pipeline (Serialized Queue):**
  - Keep raw uploaded artifacts on NAS Garage S3 (`family-docs`, off the 256GB M.2) and reuse the serialized `PDFExtractor` semaphore (`_PDF_WORK_SEMAPHORE`) so local CPU extraction stays memory-safe
  - Add a **local-only OCR backend** (`PDF_OCR_BACKEND=rapidocr` using RapidOCR ONNX CPU, ~200MB RAM) for PII-sensitive domains (`health`, `finance`, or any document flagged sensitive) so raw scans never hit Gemini Vision
  - *(Optional upgrade)* Support an optional sidecar (`docling-serve-cpu`, `UVICORN_WORKERS=1`) for complex multi-column tax forms/tables if RapidOCR + PyMuPDF falls short
  - *(Optional)* Lightweight pre-OCR blur/quality gate routing unreadable scans to a manual review queue
- [ ] **Layered Redaction & Re-hydration Middleware (Hooked into `LLMRouter`):**
  - [x] **Stage 1 (Deterministic Regex + Checksums + Admin PII Controls — live in `v0.9.0`):** Reversible local tokenization & streaming re-hydration for SSN, EIN, US routing/bank account numbers, credit/debit cards (Luhn), IBAN, and medical/policy IDs, plus Admin-configurable toggles for street addresses (`ADDR`), DOBs (`DOB`), driver's licenses (`DL`), secrets (`SECRET`), phones (`PHONE`), and emails (`EMAIL`)
  - [ ] **Stage 2 (Local NER — Microsoft Presidio):** Tuned on synthetic versions of household forms to catch names and unstructured identifiers → maps deterministically to consistent placeholders (`[PARTY_1]`, `[ACCT_1]`, `[SSN_1]`)
  - [ ] **Fail-Closed `LLMRouter` Privacy Policies (Per-Domain Configurable):**
    - `direct_cloud`: Standard path for non-sensitive domains (e.g., `kitchen` recipes & grocery circulars)
    - `tokenized_cloud`: Local OCR → tokenize PII → send redacted text to Gemini API → validate placeholder integrity → re-hydrate locally before displaying to the user
    - `local_only`: Strict local-only processing (Ollama/local extractor) with **no external fallback** for highest-sensitivity records

---

## Long-Term Horizon (Phase 6 — Isolated Personal & Financial Analytics)

### Phase 6A — Personal Health Data & Longitudinal Studies (`domain = 'health'`)
- [ ] **Data Ingestion Pipes:** Sync personal health metrics from **Google Health Connect** and **Garmin Connect** (sleep, HRV, resting HR, steps, workouts, VO2 max, weight) alongside medical/lab PDFs
- [ ] **Structured Time-Series Storage:** Dedicated Postgres tables (`health_metrics_daily`, `health_workouts`) + `documents.domain = 'health'`
- [ ] **Strict Privacy & Zero Daily-Chat Impact:**
  - Strictly `visibility = 'private'` per user (`Alex` vs `Sam`) unless explicitly shared
  - **Completely excluded** from default daily chat, general RAG search, and daily digest — queried only inside a dedicated **`Health`** analysis workspace or when explicitly requested
- [ ] **Personal Analysis:** Longitudinal trend comparisons, correlation summaries (sleep vs. training/stress), and multi-year lab result tracking

### Phase 6B — Household Financial Vault & Monthly Sync Cadence (`domain = 'finance'`)
- [ ] **Low-Friction Monthly Cadence (No Fragile Direct Bank Scraping):**
  - Leverage **Monarch Money** as the upstream account aggregator — ingest monthly transaction/cash-flow/net-worth reports (via automated Monarch sync job or structured monthly CSV/report import + recurring monthly reminder task)
  - Ingest periodic **RightCapital** financial plan snapshots and **Altruist** advisor-managed account statements/reports
- [ ] **Structured Storage:** Dedicated Postgres tables (`finance_monthly_snapshots`, `finance_accounts`, `finance_transactions`) + `documents.domain = 'finance'`
- [ ] **Strict Isolation & Zero Daily-Insight Noise:**
  - **Completely excluded** from daily digests, home insights, and default household RAG search — accessible only inside a dedicated **`Finance`** workspace or when explicitly queried
  - Enables cross-year spending comparisons, net-worth trend review, advisor meeting prep, and RightCapital plan Q&A

### Phase 6C — Packaging & Self-Hosting Distribution *(Friends / Commercial Readiness)*
- [x] First-run admin setup wizard (`AUTH_MODE=builtin`), `scrypt` passwords, HttpOnly DB sessions, CSRF & `AUTH_TRUSTED_PROXIES` (Sprint C)
- [x] Pluggable `BlobStore` (`STORAGE_BACKEND=local|s3|auto`) + pluggable `PDFExtractor` (`PDF_BACKEND=pymupdf`) + single-command `docker-compose.yml` + multi-arch (`amd64`/`arm64`) container builds + portable backup/restore CLI (Sprint C)
- [ ] Clean parameterized **Helm Chart** (`charts/krakari/`) for homelab/K3s users
- [ ] Declarative `household.yaml` bootstrap option & zero-record empty-state onboarding checklist on Home UI
- [ ] **Product-Ready Connector & Notification Defaults:** Platform-owned OAuth apps + transactional email (SES/Resend) + auto-bootstrapped VAPID/HMAC secrets so end users connect Google/notifications in 1 click without touching OpenBao or env vars (Phase 2E)

### Phase 6D — Bring Your Own AI, Storage & Pluggable Configuration *(BYOK / BYOS / Product Portability)*
> **Goal:** Make every external dependency and household assumption pluggable and UI-configurable (stored encrypted in `app_settings` with zero env-var edits or pod restarts), while removing remaining single-homelab hardcoded defaults.

- [x] **Bring Your Own AI Provider & Capability-Driven Model Router (`app/llm_router.py`, Settings → AI Provider):**
  - Central `LLMRouter` + `ProviderPreset` / `ModelCapabilities` profiles (`gemini`, `anthropic`, `openai`, `deepseek`, `openrouter`, `ollama`, `custom`) with native Anthropic Messages API & Gemini Google Search Grounding dispatch
  - Optional **per-task model routing** (`chat`, `extraction`, `vision_ocr`, `web_search`) with hot-reloading in `LLMClient`
  - Admin **Settings → AI Provider & Model Routing** UI with encrypted API key storage in `app_settings` (write-only, masked hint), capability badges, 1-click **Test Connection**, and **Reset to Env Default**
- [ ] **Pluggable Embedding Provider & "Re-embed Library" Job (`app/embeddings.py`):**
  - Support UI-configurable **Cloud Embedding presets** (`OpenAI text-embedding-3-small` at 768d, `Gemini text-embedding-004` at 768d, `Local Ollama`, `Custom`) so BYO users don't need a local Ollama pod
  - Add a background **"Re-embed Library"** worker job in `krakari-worker` whenever a household switches embedding models
- [ ] **Bring Your Own Storage (BYO Storage — Settings → Storage):**
  - Extend Sprint C's pluggable `BlobStore` (`local`, `s3`) with a **Settings → Storage** UI supporting presets for **Local Disk**, **Cloudflare R2**, **Backblaze B2**, **AWS S3**, **MinIO / Garage**, and **Google Drive**
  - Add `GoogleDriveBlobStore` reusing the Phase 2E **Google OAuth Connector** so non-technical households can store PDFs & photos directly in a `Krakari/` folder in their own Google Drive with zero S3 setup
  - Persist `storage_backend` per document (`documents.storage_backend`) + add a background worker **"Migrate Existing Files"** job so switching storage backends later never breaks older attachments
- [x] **Pluggable `NotificationChannel` Registry & De-Hardcoding `example.com` (`app/services/notifications.py`):**
  - Removed hardcoded `example.com` fallback strings (`smtp_from`, `vapid_subject`) in favor of explicit config / dynamic `PUBLIC_BASE_URL` derivation
  - Extracted a formal `NotificationChannel` protocol + registry (`ntfy`, `webpush`, `email`, extensible via `register_notification_channel(...)` for future **Resend / Amazon SES HTTPS API**, **Pushover**, **Slack / Discord / Telegram**)
- [x] **Pluggable `OCRProvider` & Unified Ingest Limits (`app/services/ingest.py`, `app/pdf_extractors.py`):**
  - Extracted a formal `OCRProvider` protocol + registry (`cloud_vision` default via `OCR_BACKEND`, ready for Phase 5B offline `rapidocr` / `tesseract` via `register_ocr_provider(...)`)
  - Unified `MAX_PDF_OCR_PAGES` into `Settings.max_pdf_ocr_pages` (`25` default) across both `ingest.py` and `pdf_extractors.py`
- [x] **Formal `ConnectorProvider` Plugin Interface (`app/services/connectors.py`):**
  - Refactored provider branching into a `ConnectorProvider` protocol (`is_configured`, `authorize_url`, `exchange_code`, `refresh_token`, `revoke_token`, `test_connection`, `get_tools`, `call_tool`, `get_briefing_items`) registered in `_CONNECTOR_PROVIDERS` so Microsoft 365, Apple iCloud (CalDAV), Notion, Todoist, and Home Assistant drop in cleanly with zero router changes
- [x] **Household Customization & Profile Settings (`app/services/household.py`, `Settings → Household Profile`):**
  - Scrubbed hardcoded `"Alex"` / `"Sam"` task-assignee defaults and added configurable **Household Profile Settings** (`household_name`, **AI Household Instructions** injected into Chat prompts, **Default Shopping Lists**, and **Pantry Storage Locations**) editable from Settings
- [x] **Hosting & Multi-Tenancy Strategy Decision ([ADR 0001](./adr/0001-single-tenant-isolation.md)):**
  - Adopted **Option A — Single-Tenant Isolated Instance & Database per Household** (strongest privacy & zero cross-tenant blast radius, paired with Docker Compose & Crossplane compositions)

---

## Future Enhancements — Multi-Role Household & Platform Polish
> **Goal:** Not required for day-to-day parent use today, but high-leverage enhancements that evolve Krakari from a great two-parent hub into an effortless, airtight operating system for a full multi-role household (parents, kids, nannies, housekeepers, and guests) while keeping the codebase lean and auditable over years of growth.

### Platform Leap — Out-of-Browser Capture, Proactive Routines & Shared Family Presence
> **Goal:** Close the everyday usability gap between a power-user household vault and an effortless, always-present family operating system — meeting family members where they already are instead of requiring them to remember to open a web tab.

- [ ] **Zero-Friction Out-of-Browser Capture Channels:**
  - Package 1-tap **iOS & Android Share Sheet Shortcuts** (photo, PDF, webpage, or voice note straight into `/api/ingest/file` / OmniComposer)
  - Add a dedicated **inbound email-forwarder address** (e.g., forward a flyer, receipt, or school notice directly into `capture_router.dispatch_capture()` with zero label setup)
  - Add an optional **Messaging Bridge (Telegram / WhatsApp / SMS)** backed by the same `CaptureDomainRegistry` and circle-visibility guards so anyone in the family can text a photo or quick question and walk away
- [ ] **Proactive Household Routines & Scheduled Nudges:**
  - Add user-configurable **scheduled agent routines** (cron/event-driven jobs running on `krakari-worker`, e.g., Sunday evening week-ahead preview, weekly circular deal check, monthly home-maintenance reminder)
  - Upgrade morning/evening push digests (`ntfy` / Native PWA Web Push) into contextual proactive nudges blending weather, schedule changes, due tasks, pet/medication schedules, and active grocery deal matches — shifting Krakari from pull-only Q&A to a proactive chief of staff
- [ ] **True Multi-User Family Space & Kitchen Wall Kiosk Mode:**
  - Add **shared interactive family chat channels** with `@krakari` mentions alongside private 1:1 threads so spouses and family members can coordinate in the same conversation and pull Krakari in on demand
  - Build a dedicated, distraction-free **Kitchen Wall / Tablet "Today" Kiosk Mode** (daily calendar, dinner plan, chores/tasks, grocery highlights, and countdowns — Hearth/Skylight-style on any spare tablet at $0 extra software cost) paired with the scoped Kid / Nanny / Housekeeper household roles below

### Multi-Role Household & Staff Experience *(Parents, Kids, Nanny & Housekeeper)*
- [ ] **Explicit Least-Privilege Circle Membership (`app/services/household.py`):** Remove the unconditional `"household"` grant from `shared_circles_for_sql()` so scoped roles (`caregivers`, `housekeeping`, `kids`, `guests`) only see circles explicitly assigned to them — keeping quotes, travel itineraries, medical bills, and parent records isolated from staff accounts
- [x] **Enforce `visibility` & `domain` Scoping on `entities` (`app/services/entities.py`, `app/routers/entities.py`, `app/services/chat.py`):** Wired migration `006`'s existing `entities.visibility` and `entities.domain` columns into `list_entities`, `list_core_entities`, `get_entity_by_id`, `lookup_entity`, and `upsert_derived_entities` so private, financial, health, and parent entities stay scoped per caller *(live on `:dev`)*
- [ ] **Role Capabilities, Nav Scoping & AI Spend Guardrails:** Add lightweight per-role capabilities (`allowed_domains`, `can_delete_shared`, `can_capture_docs`, `can_use_ai_chat`, optional daily LLM quota) and hide inaccessible nav tabs so a housekeeper or young child gets a calm, focused 2-screen mobile experience instead of the full parent command center
- [ ] **Sub-Calendar Circle Mapping:** Map specific Google sub-calendars (e.g., `Kids & School` → `caregivers`, `House & Maintenance` → `housekeeping`) into role-scoped Daily Briefings instead of exposing an entire shared family calendar
- [ ] **Shift Handoff & Issue Reporting Loop:** Low-friction 1-tap **"Leave a Handoff / Report an Issue"** flow (note + optional photo) for nannies and housekeepers that surfaces on both parents' evening Briefing and optionally proposes follow-up tasks (e.g., leaky guest sink, school poster board)
- [ ] **Zero-AI, Offline-Cached "Fridge Door" Essentials Card:** Deterministic, pinned emergency & quick-reference card at the top of `Today` scoped per circle (Nanny: child allergies, pediatrician, emergency contacts, home address; Housekeeper: entry/alarm notes, surface/appliance care, water/breaker shutoffs) — instant load with zero LLM latency
- [ ] **Per-User Language & Automatic Translation:** Optional `preferred_language` profile setting so parents author checklists and house-care notes in English while staff read checklists, query home care notes, and submit handoffs in their native language automatically
- [ ] **1-Click Staff Offboarding:** Single Admin action that deactivates the member, revokes all active sessions and Web Push subscriptions immediately, records their circle access history, and preserves notes/list items they contributed

### Backend Architecture Consolidation & Hygiene
- [x] **Unify `LLMClient` & `LLMRouter` (`app/llm.py`, `app/llm_router.py`):** Consolidated OpenAI client pooling, PII Shield redaction, and Prometheus metrics into a shared `execute_openai_completion()` / `get_openai_client()` transport layer *(live on `:dev`)*
- [ ] **Complete `ToolRegistry` Migration & Service Decomposition (`app/services/chat.py`, `ingest.py`, `connectors.py`):** Move the remaining ~540-line `_build_tool_executor()` built-in tool closures out of `chat.py` into self-contained `ToolRegistry` registrations (mirroring `kitchen_deals.py` and `kitchen_recipes.py`) and split oversized monolith modules into focused files
- [ ] **Entity Ontology Hygiene & Promotion Threshold:** Added noisy boilerplate stub filtering (`is_noisy_stub_entity()` on `:dev`); remaining: promotion thresholds, suggested merges, or a Core-vs-Auto archive tier so Contexts and LLM prompts stay sharp over years of growth
- [ ] **Error Observability & Idle Runtime Cleanup:** Added progressive idle backoff + tab-visibility pause on `GET /api/queue/activity` polling (`:dev`); remaining: surface degraded connector, notification, and object-link failures explicitly instead of silently swallowing broad `except Exception` blocks, and clean up per-PDF `RapidOCR is missing` log warnings

### Frontend Consolidation & Automated UI Confidence
- [ ] **Retire Duplicate Legacy Vault Routes & Decompose Large Views:** Retired duplicate `/timeline` and `/library` pages into `/vault?tab=...` redirects (`:dev`, keeping `/directory` for entity CRUD/merge); remaining: decompose large views (`kitchen/+page.svelte`, `OmniComposer.svelte`, `client.ts`)
- [x] **Lightweight Frontend Unit Test Suite (`Vitest`):** Added Vitest + jsdom (`npm run test`) in CI alongside `svelte-check` covering DOMPurify URI/link sanitization, inline math normalization, Vault lens matching, redirects, adaptive polling, and circle helpers *(live on `:dev`)*

---

## Backlog & Quality-of-Life Polish

### Mobile, Auth & Infrastructure
- [x] **Real-Domain Public HTTPS & Zero-VPN Remote Access (`v0.8.1`):** Provisioned real-domain Cloudflare Tunnel (`cloudflared` 2/2 HA) + Cloudflare Access (Google/OTP SSO, 7d session, TLS 1.3 Full Strict, Cache Bypass) + narrow `/api/connectors/google/callback` Bypass for OAuth redirect URIs, while keeping Tailscale/LAN available for E2EE private cluster access
- [ ] **Packaged Remote-Access Profiles (Helm / Compose Onboarding):** Expose remote access as a first-class Helm/Compose deployment profile (`lan_only` | `tailscale` | `cloudflare_tunnel` | `custom_domain`) with guided setup docs
- [ ] Migrate Terraform state (`k3s-homelab/terraform/`) from local `terraform.tfstate` to an encrypted S3/Garage remote backend for effortless multi-machine re-deployment
- [ ] *(Optional)* Enable TLS on NAS Garage S3 (`192.0.2.20:3900`) for encrypted LAN object-store traffic

### Ingestion & OCR Improvements
- [ ] Raise `MAX_PDF_OCR_PAGES` (currently `12` in `app/services/ingest.py`) and parallelize scanned-page Vision OCR (4–5 pages concurrently) to cut 20-page scanned PDF time from ~50s to ~12s
- [ ] *(Optional)* Add lightweight local offline OCR fallback (RapidOCR/Tesseract inside `krakari-worker`) for ultra-sensitive docs (passports, SSNs, tax forms) if a "no-cloud" toggle is ever wanted

### Future Drop-In Pipes
- [ ] Google Drive watched folder sync
- [ ] Home Assistant MCP integration (live home status & automations)
- [ ] Email-to-Brain forwarder address
- [ ] iOS / Android Share Sheet Shortcuts pointing at `https://brain.example.com/api/ingest/file`

---

## Recently Completed
- [x] **Gmail 1-Tap Inbox Triage, Unified `CaptureDomainRegistry` & Kitchen Precision (`v0.11.0`, Prod & Dev):**
  - **2-Lane Gmail Sync & `Vault → Inbox` (`migrations/015_gmail_sync_suggestions.sql`):** Per-account sync modes (`label_and_review` default, `label_and_auto`, `label_only`), fail-closed missing label safety, `DRAFT`/`SPAM`/`TRASH`/`SENT` filtering, `labelAdded` history support, PII-shielded metadata relevance classifier, 25 MiB attachment downloading & ingestion, thread-level suggestion deduplication, and non-blocking async S3 saves from `Vault → Inbox`.
  - **Unified Plugin Capture Architecture:** Consolidated interactive OmniComposer uploads, sync chat notes, and headless Gmail sync behind a single domain-agnostic `capture_router.dispatch_capture()` core backed by `CaptureDomainRegistry`, shared API + Worker startup `bootstrap.py`, automatic Domain Access Policy visibility clamping (`resolve_domain_visibility()`), and self-contained `kitchen_deals` and `kitchen_recipes` capture plugins (extracting structured recipe titles, ingredients, steps, and S3 originals).
  - **PII, UI & Deal Matching Polish:** JSON-safe PII rehydration (`rehydrate_json_text()`) across `LLMClient` and `LLMRouter`, clickable internal markdown links in Chat (`/kitchen?tab=deals`, `/kitchen?tab=recipes`), `Private`/circle visibility badges on Vault `Documents` & `Timeline` cards, and high-precision grocery deal-to-ingredient matching with LLM `deal_id` validation.
- [x] **Shared Household Google Accounts & Plain-Text In-App Email Viewer (`v0.10.0`, Prod & Dev):**
  - Admin-managed shared Google Calendar & Gmail accounts scoped by circle (`migrations/014_shared_connectors.sql`, `prompt=select_account consent`, full Policy editor, read-only Settings summary, multi-account Today's Briefing, optional `account` selector in chat tools, and scheduled background Gmail sync).
  - Direct `authuser`-scoped Gmail & Calendar deep links on synced records (`external_url`) and chat tools (`gmail_url`), plus a mobile-first **plain-text-only In-App Email Reader Drawer** (`GET /api/connectors/google/emails/{lookup,id}` with `Cache-Control: no-store` and zero HTML/iframe/tracking-pixel surface) for reading flight/reservation emails directly from Today's Briefing.
- [x] **Privacy Shield Hardening, Admin PII Controls & OmniComposer/Mobile Polish (`v0.9.0`, Prod & Dev):**
  - Hardened streaming PII token re-hydration and `save_note` plaintext preservation, added Admin-configurable PII Shield category toggles (`ADDR`, `DOB`, `DL`, `SECRET`, `PHONE`, `EMAIL`), fixed OmniComposer chat-flow & deals tool routing, and polished mobile/desktop responsive layouts (Today's Briefing, Kitchen, Settings, Admin, Dossiers).
- [x] **Cloudflare Tunnel + Access, Terraform Bootstrap & Strict Single-Mode Auth (`v0.8.1`, Prod & Dev):**
  - Native RS256 `Cf-Access-Jwt-Assertion` JWT verification (`app/services/cloudflare_access.py`) with strict single `AUTH_MODE` enforcement (`builtin` | `cloudflare` | `proxy` | `dev_insecure` — zero cross-mode fallback), Terraform v5 provisioning of HA `cloudflared` + TLS 1.3 `Full (Strict)` + edge Cache Bypass + 7-day Access sessions + narrow Google OAuth callback bypass + OpenBao `PII_VAULT_KEY`/`PII_HMAC_KEY` bootstrap, and zero-trust `NetworkPolicy` micro-segmentation (`cloudflared` → API `:8000` only).
- [x] **Open-Source Public Launch (`Krakari v0.8.0`), Kitchen Deals, Vault Dossiers & OOM-Safe Smart Capture (`v0.8.0`, Prod & Dev):**
  - Public rebrand to **Krakari** (`krakenators/krakari`) with full secret/PII scrub, GitHub Code Scanning & Semgrep triage, Phase 4B auto-expiring Kitchen Deals + web-grounded meal planning + auto-linked grocery deal badges, Phase 4C `object_links` knowledge graph + unified `/vault` Context Dossiers + split **Tasks** & **Lists** top-level nav, serialized OOM-safe page-by-page circular/PDF extraction, AST SQL schema-integrity test suite, and 24GB K3s node resource tuning.
- [x] **Multi-File Capture, Parallel Workers & Embedding Speedup (`v0.6.2`, Prod & Dev):**
  - Multi-file upload (up to 10 photos/PDFs/files per capture bundle with drag-and-drop & live stage progress), parallel worker concurrency (`WORKER_CONCURRENCY=4`), and ~15–20x faster local Ollama embeddings (`8 vCPUs`, `OLLAMA_NUM_PARALLEL=1`, `CHUNK_MAX_CHARS=2400`, single-item batching).
- [x] **Security Hardening S1–S4, Observability & Prod PWA (`v0.6.0`–`v0.6.1`, Prod & Dev):**
  - Full CI/supply-chain gates (Gitleaks, Semgrep, CodeQL, OSV-Scanner, Trivy, Checkov, Promptfoo, Garak, OWASP ZAP, Nuclei), cluster Kyverno + 12 zero-trust `NetworkPolicy` manifests + Falco/Falcosidekick + `kube-prometheus-stack` (Prometheus, Alertmanager, 16-panel Grafana dashboard), verified CNPG Postgres backups to NAS Garage S3 + DR recovery template, and installable PWA behind Authelia.
- [x] **Architecture Polish & Full CRUD (`v0.5.0` + Sprints A–C):**
  - Full CRUD across recipes, circles, lists, tasks, and entities; async background recipe import; linked recipe navigation pills in chat; Sprint A security/bug fixes, Sprint B modularity & PWA, Sprint C `AUTH_MODE=builtin` + pluggable `BlobStore` & `PDFExtractor` + `docker-compose.yml`.
- [x] **Phase 2B & 2C + Timeline Cleanup (`v0.4.0`, Prod & Dev):**
  - **Configurable Household Circles & Permissions (`/settings`):** Multi-circle visibility (`household`, `parents`, `private`, custom circles) synced with Authelia `Remote-Groups`, plus configurable domain policies.
  - **Tasks & Lists (`/tasks`):** Actionable tasks/deadlines/checklists/snooze/auto-recurrence + inline interactive chat **Task Cards**, paired with fast SQL running lists (`Groceries`, `Costco`, `Home Depot`, custom shopping/packing/general lists) with auto-aisle grouping.
  - **Kitchen (`/kitchen`):** Pantry/Fridge/Backstock stock & expiration tracking + isolated `domain='kitchen'` Recipe Vault (SSRF-safe URL fluff-stripper import, paste text, cookbook photo/PDF Vision OCR, 1-tap **"Add to Groceries"**).
  - **Home Daily Briefing v1:** Personalized headline, Needs Attention tasks, and Eat Soon expiring fridge/pantry items with 1-tap **`I finished it`** and **`Finished + Groceries`** action pills.
  - **Timeline Redesign (`/timeline`):** Vertical rail with category icons, Core-only filter chips, instant search, Upcoming/`Today` divider, timeframe pills, collapsible month headers, and Circle filters.
- [x] **Phase 2A — Cluster HTTPS, Authelia SSO & Traffic Cleanup:** Offline `cert-manager` Root CA (`kraken-home-ca`), wildcard TLS, Authelia v4.39 (`admins` vs `household`), strict `Remote-User` proxy-auth on prod `brain.example.com`, HTTPS + 301 across all homelab Ingresses, media Services locked to `ClusterIP`, Paperless parked at `replicas: 0`
- [x] **UI Upgrades (3-Pack):** Spacious `+` Composer with drag/drop/paste & Core-first Focus Entity picker, tabbed Directory + slide-over Entity Detail Drawer, privacy-scoped top-bar Upload Activity Pill
- [x] **Phase 1 — Pipe Foundation:** Migration `003_pipes_queue_and_scoping`, Postgres `SKIP LOCKED` worker (`krakari-worker`), live stage progress, `external_source`/`external_id`, strict `visibility` (`household` / `private`) isolation
- [x] **Phase 0 — Unified Conversational Capture:** Single conversational composer, `save_note`/`update_note`/`offer_quick_replies` tools, persistent editable in-thread cards, proposal-vs-decision nuance
- [x] **Milestones 1–3:** Household Ontology (`entities`), per-user chat threads, insights, SvelteKit Web UI, proxied S3 downloads, automated entity derivation + backfill
