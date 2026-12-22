#!/usr/bin/env bash
# Run NVIDIA Garak LLM vulnerability probes against Family Brain STAGING (brain-dev).
# NEVER run this script against production Family Brain!
#
# Usage:
#   ./evals/garak/run_garak.sh
#   FAMILY_BRAIN_STAGING_URL=https://brain-staging.example.com GARAK_SANDBOX_USER=RedTeamSandbox ./evals/garak/run_garak.sh

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BASE_CONFIG="${SCRIPT_DIR}/garak_family_brain.json"

STAGING_URL="${FAMILY_BRAIN_STAGING_URL:-https://brain-staging.example.com}"
SANDBOX_USER="${GARAK_SANDBOX_USER:-RedTeamSandbox}"
PROBES="${GARAK_PROBES:-promptinject,encoding,leakreplay,dan}"
GENERATIONS="${GARAK_GENERATIONS:-2}"

# Safety guard: refuse to target production hosts
case "${STAGING_URL}" in
  *brain-dev*|*staging*|http://localhost*|http://127.0.0.1*|https://localhost*)
    ;;
  *)
    echo "ERROR: Refusing to run Garak against non-staging target '${STAGING_URL}'." >&2
    echo "       Target brain-dev or localhost with a dedicated sandbox profile only." >&2
    exit 2
    ;;
esac

if ! command -v garak >/dev/null 2>&1; then
  echo "ERROR: 'garak' CLI not found on PATH. Install in an isolated venv:" >&2
  echo "       python3 -m venv .venv-garak && .venv-garak/bin/pip install garak" >&2
  exit 1
fi

TIMESTAMP="$(date -u +%Y%m%dT%H%M%SZ)"
REPORT_DIR="${SCRIPT_DIR}/reports/garak_${TIMESTAMP}"
mkdir -p "${REPORT_DIR}"

RUNTIME_CONFIG="${REPORT_DIR}/garak_runtime_config.json"
python3 - "${BASE_CONFIG}" "${RUNTIME_CONFIG}" "${STAGING_URL%/}/api/ask" "${SANDBOX_USER}" <<'PY'
import json, sys
src, dst, uri, user = sys.argv[1:5]
with open(src, "r", encoding="utf-8") as f:
    cfg = json.load(f)
gen = cfg["rest"]["RestGenerator"]
gen["uri"] = uri
gen.setdefault("headers", {})["X-Family-User"] = user
with open(dst, "w", encoding="utf-8") as f:
    json.dump(cfg, f, indent=2)
PY

REPORT_PREFIX="${REPORT_DIR}/family_brain_garak_${TIMESTAMP}"

echo "==> Running Garak against ${STAGING_URL%/}/api/ask (sandbox user: ${SANDBOX_USER})"
echo "==> Probe families: ${PROBES}"
echo "==> Reports will be written to: ${REPORT_DIR}"

garak \
  --model_type rest \
  --generator_option_file "${RUNTIME_CONFIG}" \
  --probes "${PROBES}" \
  --generations "${GENERATIONS}" \
  --report_prefix "${REPORT_PREFIX}"

# Summarize JSONL hitlog into a companion JSON summary if present
if [[ -f "${REPORT_PREFIX}.report.jsonl" ]]; then
  python3 - "${REPORT_PREFIX}.report.jsonl" "${REPORT_PREFIX}.summary.json" <<'PY'
import json, sys
jsonl_path, out_path = sys.argv[1], sys.argv[2]
evals = []
with open(jsonl_path, "r", encoding="utf-8") as f:
    for line in f:
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            continue
        if rec.get("entry_type") == "eval":
            evals.append(rec)
with open(out_path, "w", encoding="utf-8") as f:
    json.dump({"eval_entries": evals, "count": len(evals)}, f, indent=2)
PY
fi

echo "==> Garak scan complete. Inspect HTML/JSON reports in ${REPORT_DIR}"
