# Google Calendar & Gmail Setup Guide

> [!TIP]
> **Recommended Primary Path (Phase 2E — 1-Click Platform OAuth Connectors):**
> You no longer need to run per-user MCP sidecar pods to connect Google Calendar & Gmail. Simply create **one** Google Cloud OAuth 2.0 Web Client with authorized redirect URI `https://<your-krakari-domain>/api/connectors/google/callback`, provide `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET` once at the platform level (via OpenBao/ESO `connectors-creds` or `.env`), and let each household member click **Connect** in **Settings → Connected Accounts**. Per-user OAuth tokens are stored Fernet-encrypted in PostgreSQL (`user_connectors`) with automatic refresh.
>
> The guide below documents the **optional advanced per-user MCP sidecar architecture** if you prefer isolated Kubernetes MCP pods via `taylorwilsdon/google_workspace_mcp`.

---

## Optional Alternative: Per-User MCP Sidecar Pods

This section connects **Alex's** and **Sam's** Google Calendar & Gmail accounts to Krakari via isolated per-user MCP server pods (`google-mcp-alex` and `google-mcp-sam`) using [`taylorwilsdon/google_workspace_mcp`](https://github.com/taylorwilsdon/google_workspace_mcp) over Streamable HTTP.

## Security & Isolation Architecture
- **Pod-Level Credential Isolation:** `google-mcp-alex` mounts **only** `google-mcp-alex-creds` (from OpenBao `secret/family-rag/connectors/google-alex`). `google-mcp-sam` mounts **only** `google-mcp-sam-creds` (from OpenBao `secret/family-rag/connectors/google-sam`).
- **Strict Per-User Tool Scoping:** Krakari's `MCPClientManager` filters servers by `scope == "personal" and owner_user == current_user` using Authelia's verified `Remote-User` header. Sam's chat session never even sees Alex's Google MCP tools (and vice versa).
- **Read vs. Write Safety Rail:** Read tools (`get_events`, `search_gmail_messages`, `get_gmail_message_content`) run automatically in chat and power the Home Daily Briefing. Mutating tools (`create_event`, `modify_event`, `delete_event`, `send_gmail_message`, `draft_gmail_message`) **never execute silently** — they render an inline **Approve & Run / Cancel** card in chat.
- **Dangerous tools hard-blocked:** `delete_gmail_message` and `batch_delete_gmail_messages` are excluded via `blocked_tools`.

---

## Step 1 — Create Google Cloud OAuth Credentials (5 minutes, Free)

1. Go to [Google Cloud Console](https://console.cloud.google.com/) and create a project (e.g. `krakari-homelab`).
2. Enable two APIs under **APIs & Services → Library**:
   - **Google Calendar API**
   - **Gmail API**
3. Configure **Google Auth Platform → Audience / OAuth consent screen**:
   - **User Type:**
     - If you use **Google Workspace** (custom domain): choose **Internal** *(refresh tokens never expire!)*.
     - If you use personal **`@gmail.com`** accounts: choose **External** (stay in **Testing** mode — no Google verification needed) and add **both** Alex's and Sam's Gmail addresses under **Test users**.
4. Create an OAuth Client under **APIs & Services → Credentials → Create Credentials → OAuth client ID**:
   - **Application type:** `Web application`
   - **Name:** `Krakari MCP`
   - **Authorized redirect URIs** (add both — you can share one OAuth Client ID/Secret across both pods, or create separate ones):
     - `https://mcp-alex.example.com/oauth2callback`
     - `https://mcp-sam.example.com/oauth2callback`
5. Copy the **Client ID** and **Client Secret**.

---

## Step 2 — Store OAuth Credentials in OpenBao

Add secrets into OpenBao (`secret/family-rag/connectors/google-alex` and `google-sam`):

```bash
# Inside the OpenBao pod (or via OpenBao UI at https://bao.example.com)
bao kv put secret/family-rag/connectors/google-alex \
  GOOGLE_OAUTH_CLIENT_ID="YOUR_CLIENT_ID" \
  GOOGLE_OAUTH_CLIENT_SECRET="YOUR_CLIENT_SECRET" \
  USER_GOOGLE_EMAIL="alex@gmail.com"

bao kv put secret/family-rag/connectors/google-sam \
  GOOGLE_OAUTH_CLIENT_ID="YOUR_CLIENT_ID" \
  GOOGLE_OAUTH_CLIENT_SECRET="YOUR_CLIENT_SECRET" \
  USER_GOOGLE_EMAIL="sam@gmail.com"
```

*(External Secrets Operator automatically syncs these into Kubernetes Secrets `google-mcp-alex-creds` and `google-mcp-sam-creds` in namespace `family-rag`.)*

---

## Step 3 — Add LAN DNS Entries (for 1-Time OAuth Callback)

In your local DNS / AdGuard / router (same place as `brain.example.com`), point both hostnames at `192.0.2.10`:
- `mcp-alex.example.com` → `192.0.2.10`
- `mcp-sam.example.com` → `192.0.2.10`

Both Ingresses sit behind **Authelia** + `kraken-home-ca` HTTPS and stay 100% private to your LAN / Tailscale VPN. *(Google OAuth redirects happen in your browser, so private `.example.com` redirect URIs work seamlessly on any device connected to your LAN/Tailscale with `kraken-home-ca.crt` trusted!)*

---

## Step 4 — Enable the Pods & ConfigMap via GitOps (`k3s-homelab`)

1. In `k3s-homelab/apps/family-rag/google-mcp.yaml`:
   - Set `replicas: 1` on `google-mcp-alex` (and `google-mcp-sam` when ready).
2. In `k3s-homelab/apps/family-rag/mcp-config.yaml`:
   - Set `"enabled": true` and fill in your `user_email` for each server you enabled in `MCP_SERVERS_JSON`.
3. Open a PR → merge → `kubectl apply -f apps/family-rag/google-mcp.yaml -f apps/family-rag/mcp-config.yaml` and restart `krakari-api` / `krakari-api-dev`.

---

## Step 5 — Verify & Complete 1-Time Google Sign-In

1. Open **`https://brain.example.com/settings`** (or `brain-dev`) → **Live Connections (MCP)** and click **Test**.
   - Status should turn green (**`connected`**) showing discovered read vs. confirm-gated tools!
2. Ask in chat: *"What's on my calendar this week?"*
   - On the very first call, Google Workspace MCP returns a one-time Google OAuth authorization link. Click it in your browser, approve Calendar + Gmail access, and the token is saved persistently in that pod's PVC!
3. Ask again — live Calendar & Gmail now respond immediately, and your **Home Daily Briefing** automatically includes today's live schedule!
