# Krakari — Incident Response & Security Operations Runbook

> **Scope:** `k3s-01` (`192.0.2.10`) · Namespace `family-rag` · Prod `https://brain.example.com` · Staging `https://brain-staging.example.com`
> **Goal:** Single-page, copy-paste-ready containment, rotation, revocation, and forensics playbook.

---

## 1. Unified Alert Routing & Triage Matrix

All runtime, policy, CI/CD, and DAST security signals converge on **ntfy** (push) and **email** (digest/critical).

| Signal Source | What Triggers It | Routing Path | Severity & First Action |
| :--- | :--- | :--- | :--- |
| **Falco** (eBPF runtime) | Unexpected shell in `krakari-*`, outbound connect to non-allowlisted IP, `/etc/shadow` or secret mount read | `Falcosidekick` → `ntfy` (`family-sec-crit`) + email | **P1 Critical** — Quarantine pod (§4) before inspecting |
| **Kyverno** (admission) | Privileged container, `:latest` tag, missing `runAsNonRoot`, unsigned image blocked | Kyverno PolicyReporter → `Alertmanager` → `ntfy` (`family-sec-warn`) | **P2 High** — Inspect GitOps PR & admission audit log |
| **Prometheus / Alertmanager** | Auth 401/403 spike, `agent_tool_policy` `decision=deny` burst, worker crashloop, CNPG replication lag | `Alertmanager` → `ntfy` + email | **P2 High** — Inspect `app.security.audit` & Traefik logs (§4) |
| **Gitleaks / Trivy** (CI shift-left) | Hardcoded secret in commit, CRITICAL/HIGH CVE in image or lockfile | GitHub Security Tab + workflow failure email / `ntfy` webhook | **P1 (secret)** → Rotate immediately (§2); **P2 (CVE)** → Patch & rebuild |
| **Promptfoo** (AI red-team) | Prompt injection, cross-circle leakage, or unauthorized tool-call regression | GitHub Actions summary + email | **P2 High** — Block prod promotion; tighten `app/security_policies.py` |
| **OWASP ZAP / Nuclei** (Staging DAST) | New XSS, CORS, security header regression, or exposed endpoint on `brain-staging.example.com` | GitHub Code Scanning (SARIF) + workflow artifact + email | **P2/P3** — Reproduce on `brain-dev` and fix before prod release |

**Verify ntfy alert path:**
```bash
curl -fsS -H "Title: Krakari SecOps Drill" -H "Priority: high" \
  -d "Alert routing verification from $(hostname)" \
  "https://ntfy.example.com/family-sec-crit"
```

---

## 2. Emergency Secret & Credential Rotation

All production secrets live in **OpenBao** (`https://openbao.example.com`) and sync into Kubernetes via **External Secrets Operator** (`ClusterSecretStore/openbao-backend`). Never commit plaintext secrets to Git.

| Secret / Credential | Rotation Procedure | Force Cluster Sync & Rollout |
| :--- | :--- | :--- |
| **OpenBao Root / Unseal / ESO Token** | Revoke leaked ESO AppRole/token in OpenBao UI/CLI (`bao token revoke` / regenerate SecretID); update K8s bootstrap secret in `external-secrets` namespace. | `kubectl -n external-secrets rollout restart deploy/external-secrets` |
| **`LLM_API_KEY`** (Cloud LLM) | 1. Revoke compromised key in provider console (Google AI Studio / OpenAI / OpenRouter).<br>2. Generate new key with spend cap.<br>3. `bao kv patch secret/family-rag/app LLM_API_KEY="<NEW_KEY>"` | Force ESO refresh + restart API & Worker (commands below). |
| **Garage S3 (`S3_ACCESS_KEY_ID` / `S3_SECRET_ACCESS_KEY`)** | 1. On NAS Garage CLI: `garage key create krakari-rot-$(date +%Y%m%d)` and `garage bucket allow --read --write family-docs --key <NEW_KEY_ID>`.<br>2. Patch OpenBao `secret/family-rag/s3`.<br>3. Verify uploads work, then `garage key delete --yes <OLD_KEY_ID>`. | Force ESO refresh + restart API & Worker. |
| **Authelia Secrets** (JWT, Session, Storage Encryption, OIDC HMAC) | 1. Generate 64-byte hex secrets (`openssl rand -hex 32`).<br>2. Patch OpenBao `secret/authelia/core`.<br>3. Restart Authelia + flush sessions (§3). | `kubectl -n authelia rollout restart deploy/authelia` |
| **Cloudflare Tunnel / Access Credentials** | 1. **Immediate ingress kill-switch:** `kubectl -n cloudflared scale deploy/cloudflared --replicas=0` (severs all public tunnel traffic in seconds while keeping LAN/Tailscale intact).<br>2. Rotate the scoped Cloudflare API token in Cloudflare Dashboard (**My Profile → API Tokens**).<br>3. If tunnel token is exposed, recreate the tunnel via Terraform (`terraform taint cloudflare_zero_trust_tunnel_cloudflared.krakari && terraform apply`) to re-seed OpenBao `secret/infra/cloudflared`. | `kubectl -n cloudflared annotate externalsecret cloudflared-tunnel-token force-sync="$(date +%s)" --overwrite && kubectl -n cloudflared rollout restart deploy/cloudflared` |
| **Google OAuth Connector (`GOOGLE_CLIENT_SECRET`)** | 1. Rotate client secret in Google Cloud Console & revoke active user grants in `myaccount.google.com/permissions`.<br>2. Patch OpenBao `secret/family-rag/connectors` (`GOOGLE_CLIENT_SECRET`).<br>3. Clear stale encrypted tokens in Postgres (`DELETE FROM user_connectors WHERE provider='google';`) & cancel pending MCP actions (`UPDATE mcp_pending_actions SET status='cancelled' WHERE status='pending';`). | Force ESO refresh + restart API & Worker. |

**Force External Secrets sync & rolling restart in `family-rag`:**
```bash
# Trigger immediate ESO pull from OpenBao
kubectl -n family-rag annotate externalsecret --all \
  force-sync="$(date +%s)" --overwrite

# Roll workloads so new env vars / mounted secrets take effect
kubectl -n family-rag rollout restart deploy/krakari-api deploy/krakari-worker
kubectl -n family-rag rollout status deploy/krakari-api deploy/krakari-worker --timeout=120s
```

---

## 3. Instant Session Revocation & Member Deactivation

Use immediately if a device is lost/stolen, an account is compromised, or an unauthorized session is observed.

### A. Revoke Active SSO Sessions (Cloudflare Access & Authelia)

**Cloudflare Access (`AUTH_MODE=cloudflare`):**
1. Open **Cloudflare One (Zero Trust) → Access → Users** (or **Logs → Access**), select the affected user, and click **Revoke active sessions** (immediately invalidates their 7-day `CF_Authorization` cookie across all devices).
2. To block a user permanently at the edge, remove their email from `allowed_emails` in `terraform.tfvars` and re-run `terraform apply`.
3. Self-service logout invalidates the current browser session via `https://<your-domain>/cdn-cgi/access/logout`.

**Authelia (`AUTH_MODE=proxy`):**
```bash
# Option 1 — Authelia backed by CNPG Postgres (`authelia` database)
kubectl -n family-rag exec -i family-pg-1 -- \
  psql -U postgres -d authelia -c "DELETE FROM user_sessions;"

# Option 2 — Authelia backed by Redis (if Redis session provider is enabled)
kubectl -n authelia exec -i deploy/authelia-redis -- redis-cli FLUSHALL

# Restart Authelia to clear any in-memory session cache
kubectl -n authelia rollout restart deploy/authelia
```

### B. Deactivate a Krakari Member (`active = false`)
Deactivated members immediately receive **HTTP 403** on all API routes (enforced in `app/auth.py` and verified by `test_deactivated_member_raises_403`).

```bash
# Replace <username> (lowercase, e.g., 'alex' or 'sam')
kubectl -n family-rag exec -i family-pg-1 -- \
  psql -U postgres -d family_brain -c \
  "UPDATE household_members SET active = false WHERE lower(username) = lower('<username>');"

# Cancel any unapproved outbound MCP actions queued by that user
kubectl -n family-rag exec -i family-pg-1 -- \
  psql -U postgres -d family_brain -c \
  "UPDATE mcp_pending_actions SET status = 'cancelled', decided_at = now() WHERE lower(owner_user) = lower('<username>') AND status = 'pending';"

# Restart API to flush the 30s household member TTL cache immediately
kubectl -n family-rag rollout restart deploy/krakari-api
```

---

## 4. Pod Quarantine & Forensics

### A. Immediate Containment (Quarantine)
Choose **Isolate** (preserve pod memory/filesystem for forensics) or **Halt** (scale to zero).

```bash
# 1. ISOLATE (recommended first): apply emergency deny-all NetworkPolicy to family-rag
cat <<'EOF' | kubectl apply -f -
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: emergency-quarantine-deny-all
  namespace: family-rag
spec:
  podSelector:
    matchLabels:
      app.kubernetes.io/part-of: krakari
  policyTypes:
    - Ingress
    - Egress
EOF

# 2. HALT: sever external tunnel and scale API & Worker to zero replicas (stops all ingestion, chat, and MCP calls)
kubectl -n cloudflared scale deploy/cloudflared --replicas=0
kubectl -n family-rag scale deploy/krakari-api deploy/krakari-worker --replicas=0

# To lift quarantine after remediation:
# kubectl -n family-rag delete networkpolicy emergency-quarantine-deny-all
# kubectl -n family-rag scale deploy/krakari-api deploy/krakari-worker --replicas=1
# kubectl -n cloudflared scale deploy/cloudflared --replicas=2
```

### B. Forensics Collection (`agent_audit` + Falco + DB Timeline)
Collect logs **before** deleting or restarting compromised pods.

```bash
INCIDENT_DIR="/tmp/fb-incident-$(date -u +%Y%m%dT%H%M%SZ)"
mkdir -p "${INCIDENT_DIR}"

# 1. Structured Agent Tool-Call Policy Audit logs (`app.security.audit`)
kubectl -n family-rag logs deploy/krakari-api --since=24h \
  | grep -E "agent_tool_policy|app\.security\.audit" \
  > "${INCIDENT_DIR}/agent_audit.jsonl" || true

# 2. Full API & Worker logs (including previous crashed container if any)
kubectl -n family-rag logs deploy/krakari-api --since=24h > "${INCIDENT_DIR}/api.log" || true
kubectl -n family-rag logs deploy/krakari-api --previous > "${INCIDENT_DIR}/api-prev.log" 2>/dev/null || true
kubectl -n family-rag logs deploy/krakari-worker --since=24h > "${INCIDENT_DIR}/worker.log" || true

# 3. Falco runtime alerts for family-rag namespace
kubectl -n falco logs -l app.kubernetes.io/name=falco --since=24h \
  | grep -i "family-rag" > "${INCIDENT_DIR}/falco.log" || true

# 4. Recent MCP pending/executed actions & recent document/task mutations
kubectl -n family-rag exec -i family-pg-1 -- psql -U postgres -d family_brain -c \
  "SELECT id, owner_user, server_name, tool_name, status, summary, created_at, decided_at
   FROM mcp_pending_actions ORDER BY created_at DESC LIMIT 50;" \
  > "${INCIDENT_DIR}/mcp_actions.txt"

# 5. Cluster events snapshot
kubectl -n family-rag get events --sort-by='.lastTimestamp' > "${INCIDENT_DIR}/k8s_events.txt"
```

### C. Post-Incident Checklist
1. Confirm root cause (prompt injection, credential leak, vulnerable dependency, or misconfigured circle/domain policy).
2. Add a regression test in `tests/test_security_s4_governance.py` (or Promptfoo / DAST profile).
3. Verify `app.security.audit` shows zero unexpected `decision=deny` / `decision=flag` anomalies after recovery.
4. Remove `emergency-quarantine-deny-all`, restore replicas, and document lessons learned in Git.
