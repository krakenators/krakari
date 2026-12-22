# Family Brain & Homelab — Current Live Architecture

> **Snapshot Date:** December 11, 2026
> **Cluster:** `k3s-01` (`192.0.2.10`) · **100% Private LAN / Tailscale VPN** (zero public ports) · **Strict GitOps** (`your-org/k3s-homelab` + `your-org/family-brain`)

---

## 1. High-Level System & Network Topology

```mermaid
flowchart TB
    subgraph Clients["Clients (LAN or Tailscale VPN Only)"]
        Browser["Desktop / Mobile Browser (Trusts Kraken Home Root CA)"]
        TV["Smart TVs / Streaming Boxes (HTTP Jellyfin)"]
    end

    subgraph Edge["Single Cluster Entry Point (192.0.2.10:80 / 443)"]
        Traefik["Traefik v3 Ingress + Wildcard TLS (*.example.com)"]
        Redirect["Middleware: redirect-https (301)"]
        FwdAuth["Middleware: authelia ForwardAuth (Remote-User)"]
    end

    subgraph Identity["Identity, PKI & Secrets"]
        Authelia["Authelia v4.39 (auth.example.com)"]
        CertMgr["cert-manager (ClusterIssuer: kraken-home-ca)"]
        OpenBao["OpenBao Vault (openbao.example.com)"]
        ESO["External Secrets Operator (openbao-backend)"]
    end

    subgraph FamilyRag["Namespace: family-rag (ClusterIP Only)"]
        API["family-brain-api (FastAPI + SvelteKit SPA, Strict Remote-User)"]
        Worker["family-brain-worker (SKIP LOCKED Async Queue Consumer)"]
        DevStack["Dev Mirror (brain-dev API + Worker, Local Auth Mode)"]
        Paperless["Paperless-ngx + Redis (Parked at replicas: 0)"]
        CloudBeaver["CloudBeaver DB UI (db.example.com, Admins Only)"]
    end

    subgraph DataAI["Data, Storage & AI Engines"]
        CNPG["CNPG Postgres 18 + pgvector (family_brain, dev, paperless, authelia)"]
        Ollama["ollama-embed (nomic-embed-text, 768-d local CPU)"]
        Garage["NAS Garage S3 (192.0.2.20:3900 / family-docs)"]
        CloudLLM["Cloud LLM API (Gemini 3.5 Flash via OpenBao)"]
    end

    subgraph OtherApps["Other Homelab Services"]
        Media["Namespace: media (requests, sonarr, radarr, prowlarr, qBit+VPN — ClusterIP)"]
        External["External LAN Routes (Proxmox HTTPS :8006, Jellyfin :8096)"]
    end

    subgraph FuturePipes["Next Up: Plug-In Pipes (Phase 2B & Phase 3)"]
        MCP["Phase 2B: Per-User MCP Servers (Google Calendar / Gmail)"]
        SyncJobs["Phase 3: Stateless Sync CronJobs (gmail-sync -> /api/ingest)"]
    end

    Browser -->|HTTPS 443| Traefik
    TV -->|HTTP 80| Traefik

    Traefik --> Redirect
    Redirect --> FwdAuth
    FwdAuth <-->|Verify Session + Group| Authelia
    CertMgr -.->|Auto-Issues 10 TLS Certs| Traefik
    OpenBao -->|KV v2 Secrets| ESO
    ESO -.->|Syncs K8s Secrets| FamilyRag
    ESO -.->|Syncs K8s Secrets| Authelia

    FwdAuth -->|group:household + Remote-User| API
    FwdAuth -->|group:household + Remote-User| Paperless
    FwdAuth -->|group:admins| CloudBeaver
    FwdAuth -->|group:admins| Traefik

    Traefik -->|HTTPS| DevStack
    Traefik -->|HTTPS| OpenBao
    Traefik -->|HTTPS| Media
    Traefik -->|HTTPS / HTTP| External

    API <-->|Reads, Chat, Enqueue Jobs| CNPG
    API -->|Stream Raw Upload| Garage
    API <-->|Tool Calling + RAG Answer| CloudLLM
    API <-->|Query Vectors| Ollama

    Worker <-->|Poll ingest_jobs + Progress| CNPG
    Worker <-->|Download Blob| Garage
    Worker <-->|OCR + Metadata + Entities| CloudLLM
    Worker <-->|Batch Chunk Embeddings| Ollama

    Paperless -->|Internal ClusterIP Webhook + Secret| API
    Paperless <--> CNPG
    Authelia <--> CNPG
    CloudBeaver <--> CNPG

    API -.->|Phase 2B Scoped Tool Calls| MCP
    SyncJobs -.->|Phase 3 External ID Dedup| API
```

---

## 2. Auth, Privacy & Async Ingest Flow (Separation of Concerns)

```mermaid
sequenceDiagram
    actor User as Alex / Sam
    participant Traefik as Traefik (HTTPS)
    participant Authelia as Authelia SSO
    participant API as family-brain-api
    participant S3 as Garage S3
    participant DB as Postgres (CNPG)
    participant Worker as family-brain-worker
    participant AI as LLM + Ollama

    User->>Traefik: HTTPS Request to brain.example.com
    Traefik->>Authelia: ForwardAuth (/api/authz/forward-auth)
    alt Not Signed In
        Authelia-->>User: 302 Redirect to https://auth.example.com
    else Valid Session
        Authelia-->>Traefik: 200 OK (Remote-User: alex, Remote-Groups: admins,household)
        Traefik->>API: Forward Request + Trusted Remote-User Header
    end

    Note over API: Strict Proxy Auth rejects spoofed X-Family-User (401)
    Note over API: SQL Visibility Filter: household OR owner_user = current_user

    User->>API: Upload PDF / Photo (Household or Private)
    API->>S3: Stream Raw File to family-docs/prod/...
    API->>DB: Insert Document (queued) + Enqueue ingest_jobs row
    API-->>User: Instant Response (~0.3s) + Live Activity Pill

    loop Background Polling (SKIP LOCKED)
        Worker->>DB: Claim Next Priority Job (UI=1, Webhook=10, Sync=20)
        Worker->>S3: Download Temp File
        Worker->>AI: Vision OCR / Extract / Chunk / Embed
        Worker->>DB: Update progress_stage + Save Chunks, Events, Derived Entities
        Note over Worker: Skips shared entity enrichment when visibility = private
    end
```

---

## 3. Clean Separation of Concerns Across Layers

| Layer | Responsibility | Key Components | Current Status |
| :--- | :--- | :--- | :--- |
| **Network & TLS Edge** | Single LAN entry point (`:80/:443`), automatic HTTP→HTTPS (`301`), zero raw `LoadBalancer` app ports, offline Private PKI (`kraken-home-ca`) | Traefik v3, `cert-manager`, `kraken-wildcard-tls`, 10 active TLS certs | **Live (14/14 green)** |
| **Identity & Access** | Centralized SSO + Passkey/TOTP readiness, RBAC (`admins` vs `household`), zero plaintext secrets in Git | Authelia v4.39, OpenBao, External Secrets Operator | **Live (`brain`, `paperless`, `db`, `traefik`)** |
| **API & Interactive UX** | Fast HTTP/SSE chat, conversational capture, strict `Remote-User` identity, visibility enforcement (`household` vs `private`), global activity pill | `family-brain-api` (FastAPI + SvelteKit SPA) | **Live (Prod & Dev)** |
| **Durable Async Ingestion** | Decoupled heavy work (OCR, PDF parsing, batch embeddings, retries, stale-lock recovery, external ID deduplication) | `family-brain-worker` (`SKIP LOCKED` on `ingest_jobs`), `Paperless-ngx` *(parked at `replicas: 0`)* | **Live (Prod & Dev)** |
| **Memory & Storage** | Hybrid RAG (vector + FTS + timeline events + Household Ontology `entities`), durable object storage | CNPG Postgres 18 + `pgvector`, `ollama-embed`, NAS Garage S3 | **Live (8/8 benchmark)** |
| **Extensible Pipes *(Next)*** | Pull-based live personal tools (Calendar, Gmail) & push-based automated sync pipes | Phase 2B `MCPClientManager` + Phase 3 `gmail-sync` CronJob | **Ready to build** |
