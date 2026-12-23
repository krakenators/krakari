# Krakari — Current Live Architecture (`v0.8.1`)

> **Snapshot Date:** December 22, 2026
> **Deployment Profile:** Single-node K3s (`24 GB` RAM allocated) · **Zero Open Router Ports** (Cloudflare Tunnel + Access for external Zero-VPN web access; LAN/Tailscale for internal cluster/admin services) · **Strict GitOps** (`krakenators/krakari` + private `k3s-homelab` + Terraform v5)

---

## 1. High-Level System & Network Topology

```mermaid
flowchart TB
    subgraph ExternalClients["External Clients (Phone / Laptop Browser — Zero VPN Required)"]
        WebUser["Household Member Browser (PWA)"]
        GoogleOAuth["Google OAuth Callback (/api/connectors/google/callback)"]
    end

    subgraph CloudflareEdge["Cloudflare Edge (TLS 1.3 Full Strict + Cache Bypass)"]
        CFAccess["Cloudflare Access (Google / Email OTP, 7d Session, RS256 JWT)"]
        CFBypass["Narrow Bypass App (/api/connectors/google/callback ONLY)"]
        CFTunnel["Cloudflare Tunnel Edge"]
    end

    subgraph ClusterBoundary["K3s Cluster — Zero-Trust NetworkPolicies + Kyverno + Falco"]
        subgraph CFNS["Namespace: cloudflared (Restricted PSS)"]
            Cloudflared["cloudflared (2/2 HA Replicas, Outbound-Only Tunnel)"]
        end

        subgraph SecretsPlane["Secrets & IaC Plane (Zero App Pod Access to OpenBao)"]
            Terraform["Terraform v5 (Cloudflare + OpenBao + Random Bootstrap)"]
            OpenBao["OpenBao KV v2 (infra/cloudflared, cloudflare-access, pii, llm, s3)"]
            ESO["External Secrets Operator (ClusterSecretStore)"]
        end

        subgraph AppNS["Namespace: family-rag (Default-Deny NetworkPolicy)"]
            API["krakari-api (FastAPI + SvelteKit 5 PWA, Strict AUTH_MODE=cloudflare)"]
            Worker["krakari-worker (SKIP LOCKED Async Queue + Serialized PDF/OCR + Digests)"]
            DevStack["Dev Environment (dev-api + dev-worker -> family_brain_dev DB)"]
            CNPG["CNPG Postgres 18 + pgvector + pg_trgm (4Gi RAM, shared_buffers 1GB)"]
            Ollama["ollama-embed (nomic-embed-text 768-d, 2Gi RAM)"]
        end

        subgraph Observability["Namespace: monitoring"]
            Prom["Prometheus + Alertmanager + Grafana (16-panel dashboard)"]
            Ntfy["ntfy Push Server"]
        end
    end

    subgraph ExternalServices["External & NAS Services (Outbound-Only Egress)"]
        Garage["NAS Garage S3 (Immutable Object Storage + CNPG Backups)"]
        CloudLLM["BYO Cloud LLM Router (Gemini / Anthropic / OpenAI / Ollama)"]
        JWKS["Cloudflare Access JWKS (/cdn-cgi/access/certs)"]
    end

    WebUser -->|HTTPS TLS 1.3| CFAccess
    GoogleOAuth -->|HTTPS TLS 1.3| CFBypass
    CFAccess -->|Signed Cf-Access-Jwt-Assertion| CFTunnel
    CFBypass --> CFTunnel
    CFTunnel <==>|Outbound QUIC/TLS Tunnel| Cloudflared

    Cloudflared -->|TCP 8000 ONLY via NetworkPolicy| API
    Cloudflared -->|TCP 8000 ONLY via NetworkPolicy| DevStack

    Terraform -->|Seeds Tunnel, Access AUD, PII Keys| OpenBao
    OpenBao -->|KV v2 Sync| ESO
    ESO -.->|K8s Secrets| CFNS
    ESO -.->|K8s Secrets| AppNS

    API <-->|Reads, Chat, Tasks, Lists, Vault, Enqueue| CNPG
    API -->|Stream Raw Upload| Garage
    API <-->|Tool Calling + RAG + Web Search| CloudLLM
    API <-->|Query Embeddings| Ollama
    API -->|RS256 Public Key Fetch| JWKS

    Worker <-->|Poll ingest_jobs + smart_capture| CNPG
    Worker <-->|Download Blob| Garage
    Worker <-->|Serialized OCR + Deal/Entity Extraction| CloudLLM
    Worker <-->|Chunk Embeddings| Ollama
    Worker -->|Push Alerts & Daily Digests| Ntfy

    Prom -->|Scrape /metrics| API
    Prom -->|Scrape /metrics| Worker
```

---

## 2. Authentication, Privacy & Unified Smart Capture Flow

```mermaid
sequenceDiagram
    actor User as Household Member
    participant CF as Cloudflare Access (Edge)
    participant Tunnel as cloudflared (2/2 Pods)
    participant API as krakari-api (AUTH_MODE=cloudflare)
    participant S3 as Garage S3
    participant DB as CNPG Postgres 18
    participant Worker as krakari-worker
    participant AI as BYO LLMRouter + Ollama

    User->>CF: HTTPS Request (TLS 1.3, Cache Bypass)
    alt No Valid 7-Day CF_Authorization Session
        CF-->>User: Authenticate via Google / Email OTP
    else Valid Session
        CF->>Tunnel: Forward Request + Signed Cf-Access-Jwt-Assertion (RS256)
        Tunnel->>API: Internal ClusterIP TCP 8000 (NetworkPolicy Allowlisted)
    end

    Note over API: Verify RS256 signature via JWKS, iss, aud, exp/nbf, email allowlist
    Note over API: Rejects Remote-User/X-Family-User (strict single AUTH_MODE)
    Note over API: Enforces AccessScope: household OR owner OR user_circles

    User->>API: Smart Capture (Note, Receipt, Multi-Page PDF, or Grocery Circular)
    API->>S3: Stream Raw File to family-docs/<env>/...
    API->>DB: Insert Document + Enqueue smart_capture job
    API-->>User: Instant Response (~0.3s) + Live Top-Bar Activity Pill

    loop Background Polling (SKIP LOCKED, Serialized PDF Semaphore)
        Worker->>DB: Claim Next Priority Job
        Worker->>S3: Download Temp File
        Worker->>AI: Page-by-Page OCR / Deal or Entity Extraction / Guardrails Scan
        Worker->>AI: Chunk Embeddings (Ollama nomic-embed-text)
        Worker->>DB: Save Chunks, Events, Deals, Entities & object_links + Progress
        Note over Worker: Skips shared entity enrichment when visibility = private
    end
```

---

## 3. Separation of Concerns Across Layers

| Layer | Responsibility | Key Components | Current Status (`v0.8.1`) |
| :--- | :--- | :--- | :--- |
| **External Edge & Remote Access** | Zero-open-port HTTPS ingress, edge SSO (Google / Email OTP, 7d session), TLS 1.3 `Full (Strict)`, edge Cache Bypass, narrow OAuth callback bypass | Cloudflare Tunnel (`cloudflared:2026.12.2`, 2/2 HA), Cloudflare Access, Terraform v5 | **Live (Prod & Dev)** |
| **Secrets & IaC Bootstrap** | Declarative provisioning of Tunnel, DNS, Access policies, TLS/Cache rules, and generated internal keys (`PII_VAULT_KEY`, `PII_HMAC_KEY`, `TUNNEL_TOKEN`); **zero OpenBao credentials inside app pods** | `k3s-homelab/terraform/` → OpenBao KV v2 → External Secrets Operator (ESO) | **Live** |
| **Cluster Zero-Trust & Runtime SecOps** | Default-deny namespace micro-segmentation (`cloudflared` → API `:8000` only; zero lateral access to Postgres/OpenBao/LAN), admission enforcement, eBPF threat detection, metrics | 12+ `NetworkPolicy` manifests, Kyverno Restricted PSS, Falco + Falcosidekick, Prometheus + Grafana | **Live (S1–S4 Complete)** |
| **API, Auth & Mobile-First PWA** | Strict single-mode auth (`builtin` / `cloudflare` / `proxy` / `dev_insecure`), Today Briefing, Chat, Tasks & Lists, Kitchen Deals/Recipes/Pantry, Vault & Context Dossiers, `object_links`, BYO AI Router, 1-Click Connectors | `krakari-api` (FastAPI + SvelteKit 5 PWA, `ghcr.io/krakenators/krakari`) | **Live (`v0.8.1` Prod & `:dev`)** |
| **Durable Async Ingestion** | Decoupled heavy extraction (serialized OOM-safe circular/PDF OCR, batch embeddings, auto-deal matching, retries, stale-lock recovery, notification & digest scheduler) | `krakari-worker` (`SKIP LOCKED` on `ingest_jobs`, `2Gi` / `2 CPU`), Native PWA Push (auto-bootstrapped VAPID) + ntfy | **Live (`v0.8.1` Prod & `:dev`)** |
| **Memory, Storage & Backups** | Hybrid RAG (768-d `pgvector` + FTS + timeline events + Household Ontology `entities` + `object_links`), immutable document blobs, encrypted OAuth tokens, automated DB backups | CNPG Postgres 18 (`4Gi`, `shared_buffers: 1GB`), `ollama-embed` (`2Gi`), NAS Garage S3 | **Live** |
| **Next Up (Phase 3 & 5B)** | Automated `gmail-sync` History ID pipe, Postgres `domain_events` outbox, and Phase 5B Privacy Shield (local-first RapidOCR + `pii_vault` reversible PII tokenization) | `user_connectors` Migration `012`, `pii_vault` DB, `LLMRouter` privacy policies | **Queued on Roadmap** |
