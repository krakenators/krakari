# ADR 0001: Single-Tenant Isolated Instance & Database per Household

- **Status:** Accepted
- **Date:** 2026-12-23
- **Applies To:** `krakari` application schema (Migrations `012+`), packaging, and hosted/self-hosted deployment topology

---

## Context

Krakari stores highly sensitive household records — medical visits, prescriptions, home/vehicle documents, personal calendars/emails, and (in Phase 5B & 6A/6B) tax forms, PII vaults, personal health metrics, and household financial snapshots.

Before expanding into automated connectors (`gmail-sync`), Postgres `domain_events`, `pii_vault`, `health`, and `finance` tables, we must decide between two multi-household architectures:

1. **Option A — Single-Tenant Isolated Instance & Database per Household:**
   Each household runs its own isolated `krakari-api` + `krakari-worker` deployment, dedicated PostgreSQL database (or dedicated Postgres cluster), isolated object-storage bucket/prefix, and independent encryption keys (`APP_ENCRYPTION_KEY`, `PII_VAULT_KEY`, `PII_HMAC_KEY`).
2. **Option B — Shared Multi-Tenant SaaS Database (`household_id` + Postgres RLS):**
   All households share a single application pool and database, separated logically via `household_id` foreign keys and PostgreSQL Row-Level Security (RLS) policies on every table, index, query, cache, and background worker job.

---

## Decision

**We adopt Option A: Single-Tenant Isolated Instance & Database per Household.**

Every Krakari deployment owns exactly one household boundary. Within a household, access control continues to use Krakari's declarative **Circles & Domain Policies** (`household`, `parents`, `admins`, `private`, and custom circles enforced via `AccessScope`).

---

## Rationale

1. **Strongest Privacy & Blast-Radius Guarantee:** A bug in a SQL query, RAG retrieval filter, cache key, or background job can *never* leak one family's medical, tax, or financial data into another family's instance.
2. **Cryptographic Isolation:** Each household has completely independent encryption keys (`APP_ENCRYPTION_KEY`, `PII_VAULT_KEY`, `PII_HMAC_KEY`), object storage prefixes/buckets, and `AUTH_MODE` provider (`builtin`, `cloudflare`, or `proxy`).
3. **Zero `household_id` Schema Churn:** Migrations `012+` (`user_connectors` sync cursors, `domain_events`, `pii_vault`, `health_*`, `finance_*`) stay clean, fast, and simple without carrying redundant tenant columns and RLS policies on every query.
4. **Effortless Portability, Export & Deletion:** Portable backups (`python -m app.cli backup`) and GDPR/right-to-erasure deletion map 1:1 to a single database and blob store.
5. **Declarative Multi-Household Provisioning:** Self-hosters use Docker Compose (`docker-compose.yml`), while managed/homelab operators can stamp out isolated household stacks declaratively using **Crossplane Compositions** (reconciling namespace, CNPG database, OpenBao/ESO keys, Cloudflare Tunnel/Access, and Krakari workloads from a single `HouseholdStack` claim).

---

## Consequences & Revisit Criteria

- **Positive:** Maximum data isolation for sensitive personal/financial/health domains, simpler SQL & worker code, and clean compatibility with local-first self-hosting.
- **Trade-off:** Higher baseline memory/compute overhead per household compared to a shared multi-tenant database (~256–512 MiB idle per household instance).
- **When to Revisit:** Only if Krakari later operates a high-volume, low-ARPU public SaaS tier where per-household container/DB unit economics outweigh physical isolation — in which case Option B would be introduced intentionally with mandatory Postgres RLS and automated cross-tenant isolation tests.
