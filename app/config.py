from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # Runtime environment & household identity
    app_env: str = "prod"
    household_name: str = "Krakari"
    family_profiles: str = "Alex,Sam"
    default_user: str = "Alex"

    # Authentication mode (strictly single-mode; no cross-mode fallback):
    # "dev_insecure" (LAN switcher), "proxy" (Authelia/Authentik),
    # "cloudflare" (Cloudflare Access RS256 JWT), or "builtin" (cookie sessions).
    # Note: legacy `AUTH_REQUIRE_PROXY_HEADER=true` activates "proxy" mode when `AUTH_MODE` is unset.
    auth_mode: str = ""
    auth_require_proxy_header: bool = False
    auth_proxy_user_header: str = "Remote-User"
    auth_proxy_groups_header: str = "Remote-Groups"
    auth_trusted_proxies: str = ""  # Optional comma-separated CIDRs (e.g. "10.0.0.0/8,172.16.0.0/12")
    auth_session_ttl_days: int = 30
    auth_logout_url: str = ""
    cf_access_team_domain: str = ""  # e.g. myteam.cloudflareaccess.com
    cf_access_aud: str = ""  # Comma-separated Cloudflare Access Application AUD tag(s)
    cf_access_email_map: str = ""  # Optional CSV email=username map (e.g. "alex@example.com=Alex")

    # PostgreSQL
    database_url: str = "postgresql://app:changeme@localhost:5432/family_brain"

    # Embeddings (OpenAI-compatible: local Ollama, OpenAI, Gemini, etc.)
    embedding_base_url: str = "http://localhost:11434/v1"
    embedding_api_key: str = "ollama"
    embedding_model: str = "nomic-embed-text"
    embedding_dimensions: int = 768
    embedding_use_nomic_prefixes: bool | None = None  # Auto-detected if None (True for nomic* models)

    # Reasoning / Extraction LLM (OpenAI-compatible)
    llm_base_url: str = "https://api.openai.com/v1"
    llm_api_key: str = ""
    llm_model: str = "gpt-4o-mini"

    # Pluggable Blob Storage (`auto` | `local` | `s3`)
    storage_backend: str = "auto"
    local_storage_dir: str = "/data/blobs"
    s3_endpoint_url: str = ""
    s3_region: str = "us-east-1"
    s3_bucket: str = "family-docs"
    s3_prefix: str = ""
    s3_access_key_id: str = ""
    s3_secret_access_key: str = ""
    s3_addressing_style: str = "path"

    # Pluggable PDF & OCR extraction backends (`pymupdf` / `cloud_vision` defaults;
    # custom backends via register_pdf_extractor / register_ocr_provider)
    pdf_backend: str = "pymupdf"
    ocr_backend: str = "cloud_vision"
    max_pdf_ocr_pages: int = 25

    # Chunking defaults
    chunk_max_chars: int = 1200
    chunk_overlap_chars: int = 180

    # Optional Paperless-ngx companion integration
    paperless_url: str = ""
    paperless_token: str = ""
    paperless_webhook_secret: str = ""

    # Durable Postgres ingest worker queue
    use_async_worker_queue: bool = False
    worker_poll_interval_seconds: float = 1.0
    worker_stale_lock_seconds: int = 300
    worker_heartbeat_path: str = "/tmp/krakari-worker.heartbeat"
    worker_metrics_port: int = 9100  # Set 0 to disable worker /metrics HTTP server
    worker_concurrency: int = 4  # Parallel background ingest jobs per worker process (1..16)
    max_upload_bytes: int = 50 * 1024 * 1024  # 50 MiB default upload limit

    # Generic MCP Client (Phase 2D: Streamable HTTP / SSE live external tools)
    mcp_servers_json: str = "[]"
    mcp_tool_cache_ttl_seconds: int = 120
    mcp_request_timeout_seconds: float = 15.0
    mcp_briefing_timeout_seconds: float = 3.5

    # Runtime AI Guardrails (Phase S3: disabled by default for zero latency overhead)
    guardrails_enabled: bool = False
    guardrails_mode: str = "log_only"  # log_only | enforce
    guardrails_backend: str = "builtin"  # builtin | llm_guard

    # Phase 5B Privacy Shield — Deterministic Stage 1 PII Redaction & Reversible Tokenization
    pii_shield_enabled: bool = True
    pii_privacy_policy: str = "tokenized_cloud"  # direct_cloud | tokenized_cloud | local_only
    pii_vault_key: str = ""  # Optional dedicated key (OpenBao secret/family-rag/pii); falls back to APP_ENCRYPTION_KEY
    pii_hmac_key: str = ""  # Optional dedicated HMAC key for deterministic placeholder reuse
    pii_token_ttl_days: int = 30

    # Optional JSON override for LLM pricing per 1M tokens: {"gemini-3.5-flash": [1.5, 9.0]}
    llm_pricing_json: str = ""

    # Notifications, Daily Digest & One-Tap Actions (ntfy, SMTP Email, Native PWA Web Push)
    public_base_url: str = ""  # e.g. https://brain.example.com
    notification_action_secret: str = ""  # HMAC key for signed one-tap action links
    ntfy_base_url: str = ""  # e.g. http://ntfy.monitoring.svc.cluster.local
    ntfy_token: str = ""  # Optional Bearer token when ntfy auth is enabled
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_username: str = ""
    smtp_password: str = ""
    smtp_from: str = ""
    smtp_use_tls: bool = True
    vapid_public_key: str = ""
    vapid_private_key: str = ""
    vapid_subject: str = ""  # Optional e.g. "mailto:admin@your-domain.com" (auto-derived from PUBLIC_BASE_URL if unset)

    # Zero-Friction Connectors & Token Vault (Phase 2E)
    app_encryption_key: str = ""  # Optional master key for encrypting OAuth tokens & auto-secrets in Postgres
    google_oauth_client_id: str = ""
    google_oauth_client_secret: str = ""
    google_oauth_scopes: str = (
        "openid email profile "
        "https://www.googleapis.com/auth/calendar.events "
        "https://www.googleapis.com/auth/gmail.readonly "
        "https://www.googleapis.com/auth/gmail.compose"
    )

    @property
    def effective_auth_mode(self) -> str:
        explicit = (self.auth_mode or "").strip().lower()
        if explicit in ("builtin", "proxy", "cloudflare", "dev_insecure"):
            return explicit
        if self.auth_require_proxy_header:
            return "proxy"
        return "dev_insecure"

    @property
    def cloudflare_access_configured(self) -> bool:
        return bool((self.cf_access_team_domain or "").strip() and (self.cf_access_aud or "").strip())

    @property
    def effective_nomic_prefixes(self) -> bool:
        if self.embedding_use_nomic_prefixes is not None:
            return self.embedding_use_nomic_prefixes
        return "nomic" in (self.embedding_model or "").lower()

    @property
    def profiles(self) -> list[str]:
        parsed = [p.strip() for p in self.family_profiles.split(",") if p.strip()]
        return parsed or ["Admin"]


@lru_cache
def get_settings() -> Settings:
    return Settings()
