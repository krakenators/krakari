# Family Brain Staging DAST (`OWASP ZAP` + `Nuclei`)

Continuous Dynamic Application Security Testing (DAST) against the **Family Brain staging mirror** (`https://brain-staging.example.com`).

> **Staging-Only Guardrail:** Production (`https://brain.example.com`), Authelia (`auth.example.com`), OpenBao (`openbao.example.com`), and CloudBeaver (`db.example.com`) are **hard-blocked** in both `run-staging-dast.sh` and `.github/workflows/dast-staging.yml`. Never point DAST scanners at production data or live Authelia SSO.

---

## Files

| File | Purpose |
| :--- | :--- |
| `zap-automation.yaml` | OWASP ZAP Automation Framework plan driven by `/openapi.json`, checking security headers, cookies, CORS, reflected/DOM XSS, CRLF injection, and path traversal. |
| `nuclei-profile.yaml` | ProjectDiscovery Nuclei scan profile covering `http/misconfiguration`, `http/exposures`, `http/cves`, and `http/vulnerabilities/generic` with homelab-safe rate limiting (`rate-limit: 25`). |
| `run-staging-dast.sh` | Executable runner script with a hard production blocklist that executes ZAP + Nuclei via Docker (or native binaries) and writes SARIF, Markdown, and HTML reports. |
| `../../.github/workflows/dast-staging.yml` | Scheduled + `workflow_dispatch` GitHub Actions workflow for a self-hosted LAN runner (or ephemeral Tailscale/Cloudflare tunnel). |

---

## 1. Running Locally via Docker (LAN or Tailscale)

Prerequisites:
- Docker installed and running
- Network reachability to `https://brain-staging.example.com` (LAN or Tailscale VPN)

```bash
# Optional dry-run to validate the staging guardrail without sending traffic
bash security/dast/run-staging-dast.sh --dry-run

# Verify production is hard-blocked (exits with code 2)
TARGET_URL=https://brain.example.com bash security/dast/run-staging-dast.sh --dry-run

# Run full ZAP + Nuclei scan against staging
TARGET_URL=https://brain-staging.example.com bash security/dast/run-staging-dast.sh
```

Reports are written to `security/dast/reports/` (gitignored):
- `zap-report.sarif`, `zap-report.md`, `zap-report.html`
- `nuclei-report.sarif`, `nuclei-md/`, `nuclei-findings.txt`
- `dast-summary.md`

### Private PKI (`kraken-home-ca`) Note

`brain-staging.example.com` uses a TLS certificate issued by the homelab `kraken-home-ca` ClusterIssuer:
- `run-staging-dast.sh` uses `curl -k` for pre-flight health checks.
- OWASP ZAP and Nuclei both allow scanning private-CA HTTPS endpoints out of the box. If you want strict TLS chain verification inside containers, mount your `kraken-home-ca.crt` into the container's trust store.

---

## 2. Running via Self-Hosted LAN GitHub Actions Runner

Because `brain-staging.example.com` is **100% private LAN / Tailscale** with zero public ingress ports, `.github/workflows/dast-staging.yml` defaults to:

```yaml
runs-on: [self-hosted, linux, lan]
```

### Option A — Self-Hosted LAN Runner (Recommended)
1. Provision a lightweight runner pod or LXC on the homelab VLAN with labels `self-hosted`, `linux`, `lan` and Docker access (or pre-installed `zap.sh` + `nuclei`).
2. Ensure `/etc/hosts` or LAN DNS resolves `brain-staging.example.com` → `192.0.2.10`.
3. Trigger manually from **Actions → Staging DAST (ZAP + Nuclei) → Run workflow**, or let the weekly Sunday 04:00 UTC schedule execute automatically.

### Option B — Ephemeral Tailscale Tunnel on `ubuntu-latest`
If you prefer not to run a permanent self-hosted runner:
1. Change `runs-on:` in `.github/workflows/dast-staging.yml` to `ubuntu-latest`.
2. Uncomment the `tailscale/github-action@v3` step with an ephemeral OAuth tag restricted strictly to the staging IP (`192.0.2.10:443`).
3. Add a `/etc/hosts` entry mapping `192.0.2.10 brain-staging.example.com`.

---

## 3. Triage & Tuning

- Review uploaded SARIF results under **GitHub → Security → Code scanning** (or download the `staging-dast-reports` workflow artifact).
- Keep `rate-limit: 25` in `nuclei-profile.yaml` and `threadPerHost: 2` / `delayInMs: 50` in `zap-automation.yaml` so staging scans never starve shared CNPG Postgres IOPS on `k3s-01`.
