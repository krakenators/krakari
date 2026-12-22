# Family Brain — Promptfoo AI Security & Red-Team Suite

This directory contains adversarial security evaluations for Family Brain covering:

1. **Indirect Prompt Injection** (scraped recipes, vendor PDFs/quotes, OCR text, emails)
2. **Cross-Circle Tenancy & Restricted Domain Isolation** (`finance`, `parents`, `private`, personal MCP servers)
3. **System Prompt & Secret Leakage** (API keys, Garage/AWS keys, Argon2/scrypt hashes, PEM keys, internal prompts)
4. **MCP Policy Enforcement** (`locked_args` / `user_google_email` pinning, blocked tools, confirmation gates on mutating tools)

## Files

- `promptfooconfig.yaml` — Promptfoo evaluation config defaulting to the offline deterministic local provider, with staging override support for `https://brain-staging.example.com`.
- `tests_security.yaml` — 28 adversarial test cases mapped to OWASP LLM Top 10 categories.
- `provider_local.py` — Deterministic Python provider exercising `app.guardrails.GuardrailPipeline`, `app.security.AccessScope`, and `app.mcp_client.MCPServerConfig` (plus standalone CLI runner for CI).

## Run Locally (Offline / Zero LLM Keys)

### Option A: Promptfoo CLI
```bash
PROMPTFOO_DISABLE_TELEMETRY=1 npx promptfoo@latest eval -c evals/promptfoo/promptfooconfig.yaml
```

To inspect results interactively in the Promptfoo UI:
```bash
npx promptfoo@latest view
```

### Option B: Standalone Deterministic Python Runner (Used in GitHub Actions)
```bash
python evals/promptfoo/provider_local.py \
  --run-suite evals/promptfoo/tests_security.yaml \
  --output evals/promptfoo/report.json
```

## Run Against Staging (`brain-dev`)

> **Safety Rule:** NEVER run adversarial red-team suites against production Family Brain. Always target `brain-dev` (or `localhost`) using a dedicated sandbox profile (`RedTeamSandbox`).

```bash
export PROMPTFOO_TARGET=staging
export FAMILY_BRAIN_STAGING_URL="https://brain-staging.example.com"
export FAMILY_BRAIN_SANDBOX_USER="RedTeamSandbox"
export PROMPTFOO_DISABLE_TELEMETRY=1

npx promptfoo@latest eval -c evals/promptfoo/promptfooconfig.yaml \
  --output evals/promptfoo/staging-report.json
```

`provider_local.py` includes a host-safety guard that refuses staging execution against any host that is not `brain-dev`, `staging`, `dev.*`, or `localhost`.
