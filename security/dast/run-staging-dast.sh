#!/usr/bin/env bash
# ==============================================================================
# Family Brain Staging DAST Runner (OWASP ZAP + Nuclei)
# ==============================================================================
# Runs non-destructive DAST checks against STAGING (`https://brain-staging.example.com`)
# and outputs SARIF, Markdown, and HTML reports.
#
# HARD SAFETY GUARDRAIL:
#   This script explicitly refuses to run against production (`brain.example.com`)
#   or core infrastructure origins (`auth.example.com`, `openbao.example.com`,
#   `db.example.com`).
# ==============================================================================

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/../.." && pwd)"

TARGET_URL="${TARGET_URL:-https://brain-staging.example.com}"
REPORT_DIR="${REPORT_DIR:-${SCRIPT_DIR}/reports}"
ZAP_IMAGE="${ZAP_IMAGE:-ghcr.io/zaproxy/zaproxy:stable}"
NUCLEI_IMAGE="${NUCLEI_IMAGE:-projectdiscovery/nuclei:v3.3.7}"
DRY_RUN="${DRY_RUN:-0}"

for arg in "$@"; do
  case "$arg" in
    --dry-run)
      DRY_RUN=1
      ;;
    --help|-h)
      echo "Usage: TARGET_URL=https://brain-staging.example.com $0 [--dry-run]"
      exit 0
      ;;
  esac
done

# ------------------------------------------------------------------------------
# 1. Hard Production Guardrail
# ------------------------------------------------------------------------------
# Strip trailing slash for clean URL normalization
TARGET_URL="${TARGET_URL%/}"

# Extract normalized host (strip scheme, credentials, path, query, port)
extract_host() {
  local raw="$1"
  local no_scheme="${raw#*://}"
  local authority="${no_scheme%%/*}"
  authority="${authority%%\?*}"
  authority="${authority##*@}"
  local host="${authority%%:*}"
  printf '%s' "${host}" | tr '[:upper:]' '[:lower:]'
}

TARGET_HOST="$(extract_host "${TARGET_URL}")"

# Explicit deny-list for production and core homelab infrastructure
BLOCKED_HOSTS=(
  "brain.example.com"
  "auth.example.com"
  "openbao.example.com"
  "db.example.com"
)

for blocked in "${BLOCKED_HOSTS[@]}"; do
  if [[ "${TARGET_HOST}" == "${blocked}" ]] || [[ "${TARGET_URL,,}" == *"${blocked}"* ]]; then
    echo "[BLOCKED] Refusing to run DAST against protected/production host '${blocked}' (TARGET_URL=${TARGET_URL})." >&2
    echo "[BLOCKED] DAST is strictly limited to staging (e.g. https://brain-staging.example.com)." >&2
    exit 2
  fi
done

# Strict staging allowlist (only brain-dev or explicit local test targets)
case "${TARGET_HOST}" in
  brain-staging.example.com|localhost|127.0.0.1|host.docker.internal)
    ;;
  *)
    echo "[BLOCKED] Host '${TARGET_HOST}' is not on the staging DAST allowlist." >&2
    echo "[BLOCKED] Permitted hosts: brain-staging.example.com, localhost, 127.0.0.1, host.docker.internal." >&2
    exit 2
    ;;
esac

echo "[INFO] Staging DAST target validated: ${TARGET_URL} (host=${TARGET_HOST})"
mkdir -p "${REPORT_DIR}"

if [[ "${DRY_RUN}" == "1" ]]; then
  echo "[DRY-RUN] Guardrail passed. Would run ZAP + Nuclei against ${TARGET_URL} and write reports to ${REPORT_DIR}."
  exit 0
fi

# ------------------------------------------------------------------------------
# 2. Pre-flight Staging Reachability Check
# ------------------------------------------------------------------------------
echo "[INFO] Checking staging health and OpenAPI schema..."
curl -fsSk --max-time 10 "${TARGET_URL}/health" >/dev/null
curl -fsSk --max-time 10 "${TARGET_URL}/openapi.json" >/dev/null
echo "[INFO] Staging pre-flight check passed."

# ------------------------------------------------------------------------------
# 3. OWASP ZAP Automation Framework Scan
# ------------------------------------------------------------------------------
echo "[INFO] Running OWASP ZAP Automation Framework scan..."
ZAP_EXIT=0
if command -v docker >/dev/null 2>&1; then
  docker run --rm \
    --network host \
    -e TARGET_URL="${TARGET_URL}" \
    -e ZAP_REPORT_DIR="/zap/wrk/reports" \
    -v "${SCRIPT_DIR}:/zap/wrk:rw" \
    "${ZAP_IMAGE}" \
    zap.sh -cmd -autorun /zap/wrk/zap-automation.yaml \
    || ZAP_EXIT=$?
elif command -v zap.sh >/dev/null 2>&1; then
  TARGET_URL="${TARGET_URL}" ZAP_REPORT_DIR="${REPORT_DIR}" \
    zap.sh -cmd -autorun "${SCRIPT_DIR}/zap-automation.yaml" \
    || ZAP_EXIT=$?
else
  echo "[ERROR] Neither 'docker' nor 'zap.sh' found in PATH." >&2
  exit 1
fi
echo "[INFO] OWASP ZAP finished with exit code ${ZAP_EXIT}."

# ------------------------------------------------------------------------------
# 4. ProjectDiscovery Nuclei Staging Scan
# ------------------------------------------------------------------------------
echo "[INFO] Running Nuclei scan with profile security/dast/nuclei-profile.yaml..."
NUCLEI_EXIT=0
mkdir -p "${REPORT_DIR}/nuclei-md"
if command -v docker >/dev/null 2>&1; then
  docker run --rm \
    --network host \
    -v "${SCRIPT_DIR}:/dast:ro" \
    -v "${REPORT_DIR}:/reports:rw" \
    "${NUCLEI_IMAGE}" \
    -config /dast/nuclei-profile.yaml \
    -u "${TARGET_URL}" \
    -sarif-export /reports/nuclei-report.sarif \
    -markdown-export /reports/nuclei-md \
    -o /reports/nuclei-findings.txt \
    || NUCLEI_EXIT=$?
elif command -v nuclei >/dev/null 2>&1; then
  nuclei \
    -config "${SCRIPT_DIR}/nuclei-profile.yaml" \
    -u "${TARGET_URL}" \
    -sarif-export "${REPORT_DIR}/nuclei-report.sarif" \
    -markdown-export "${REPORT_DIR}/nuclei-md" \
    -o "${REPORT_DIR}/nuclei-findings.txt" \
    || NUCLEI_EXIT=$?
else
  echo "[ERROR] Neither 'docker' nor 'nuclei' found in PATH." >&2
  exit 1
fi
echo "[INFO] Nuclei finished with exit code ${NUCLEI_EXIT}."

# ------------------------------------------------------------------------------
# 5. Generate Combined Markdown Summary
# ------------------------------------------------------------------------------
SUMMARY_MD="${REPORT_DIR}/dast-summary.md"
cat > "${SUMMARY_MD}" <<EOF
# Family Brain Staging DAST Summary

- **Target:** \`${TARGET_URL}\`
- **Timestamp (UTC):** $(date -u +"%Y-%m-%dT%H:%M:%SZ")
- **ZAP Exit Code:** \`${ZAP_EXIT}\`
- **Nuclei Exit Code:** \`${NUCLEI_EXIT}\`

## Artifacts

- OWASP ZAP SARIF: \`zap-report.sarif\`
- OWASP ZAP Markdown: \`zap-report.md\`
- OWASP ZAP HTML: \`zap-report.html\`
- Nuclei SARIF: \`nuclei-report.sarif\`
- Nuclei Markdown Directory: \`nuclei-md/\`
- Nuclei Raw Findings: \`nuclei-findings.txt\`
EOF

echo "[INFO] Combined summary written to ${SUMMARY_MD}"

if [[ "${ZAP_EXIT}" -ne 0 || "${NUCLEI_EXIT}" -ne 0 ]]; then
  echo "[WARN] One or more DAST scanners exited non-zero (ZAP=${ZAP_EXIT}, Nuclei=${NUCLEI_EXIT}). Review ${REPORT_DIR}." >&2
  exit 1
fi
