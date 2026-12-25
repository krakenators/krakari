"""Phase 5B Privacy Shield — Deterministic Stage 1 PII Redaction & Reversible Tokenization.

Prevents sensitive identifiers (SSNs, EINs, Luhn-validated payment cards,
ABA-validated US bank routing numbers, contextual bank account numbers, and
mod-97-validated IBANs) from crossing external LLM API boundaries in plaintext.

Design guarantees:
- Pure-Python, zero LLM tokens, sub-millisecond fast path when no patterns match.
- Fail-closed: if `pii_privacy_policy == "local_only"` on a non-local endpoint,
  or if tokenization fails unexpectedly, outbound cloud calls are blocked.
- Consistent placeholders within a request (`[SSN_1]`, `[CARD_1]`, `[ROUTING_1]`,
  `[ACCT_1]`, `[EIN_1]`, `[IBAN_1]`) with exact local re-hydration.
- When Postgres is initialized, encrypted ciphertext + deterministic HMAC hashes
  are persisted to `pii_entity_tokens` with TTL expiration (never plaintext PII).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import ipaddress
import logging
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import urlparse

from cryptography.fernet import Fernet

from app.config import get_settings
from app.db import get_conn, is_pool_initialized

logger = logging.getLogger(__name__)


class PrivacyPolicyBlockedError(RuntimeError):
    """Raised when the active PII privacy policy blocks an outbound LLM request."""


# ---------------------------------------------------------------------------
# Checksum Validators (Keep False Positives Near Zero)
# ---------------------------------------------------------------------------


def _luhn_valid(digits: str) -> bool:
    if not digits.isdigit() or not (13 <= len(digits) <= 19):
        return False
    if len(set(digits)) == 1:
        return False
    total = 0
    reverse = digits[::-1]
    for idx, ch in enumerate(reverse):
        n = int(ch)
        if idx % 2 == 1:
            n *= 2
            if n > 9:
                n -= 9
        total += n
    return total % 10 == 0


def _aba_routing_valid(digits: str) -> bool:
    if len(digits) != 9 or not digits.isdigit():
        return False
    d = [int(c) for c in digits]
    checksum = 3 * (d[0] + d[3] + d[6]) + 7 * (d[1] + d[4] + d[7]) + (d[2] + d[5] + d[8])
    return checksum % 10 == 0


def _iban_mod97_valid(raw: str) -> bool:
    cleaned = re.sub(r"[\s-]", "", raw).upper()
    if not (15 <= len(cleaned) <= 34):
        return False
    if not re.fullmatch(r"[A-Z]{2}\d{2}[A-Z0-9]+", cleaned):
        return False
    rearranged = cleaned[4:] + cleaned[:4]
    numeric = "".join(str(ord(ch) - 55) if ch.isalpha() else ch for ch in rearranged)
    try:
        return int(numeric) % 97 == 1
    except ValueError:
        return False


def is_local_llm_base_url(base_url: str | None) -> bool:
    """Return True when `base_url` targets localhost, loopback, or a private/cluster host."""
    raw = (base_url or "").strip()
    if not raw:
        return False
    host = (urlparse(raw).hostname or "").strip().lower()
    if not host:
        return False
    if host in ("localhost", "host.docker.internal") or host.endswith((".local", ".svc.cluster.local")):
        return True
    try:
        ip = ipaddress.ip_address(host)
        return ip.is_loopback or ip.is_private
    except ValueError:
        # Bare Docker/Kubernetes service name (e.g. `ollama` or `ollama-embed`)
        return "." not in host


# ---------------------------------------------------------------------------
# Stage 1 Deterministic Patterns
# ---------------------------------------------------------------------------

# Hyphenated SSN (excludes invalid area numbers 000, 666, 900-999, group 00, serial 0000)
_SSN_HYPHEN_RE = re.compile(
    r"\b(?!000|666|9\d{2})\d{3}-(?!00)\d{2}-(?!0000)\d{4}\b"
)
# Contextual unhyphenated or space-separated SSN
_SSN_LABELED_RE = re.compile(
    r"(?i)\b(?:ssn|social\s+security(?:\s+(?:number|no\.?|#))?)\s*[:#=-]?\s*"
    r"((?!000|666|9\d{2})\d{3}[\s-]?(?!00)\d{2}[\s-]?(?!0000)\d{4})\b"
)
# Contextual EIN / FEIN / Tax ID
_EIN_LABELED_RE = re.compile(
    r"(?i)\b(?:ein|fein|tax\s*id(?:\s*(?:number|no\.?|#))?)\s*[:#=-]?\s*(\d{2}-\d{7})\b"
)
# Payment card candidate (validated strictly with Luhn checksum)
_CARD_CANDIDATE_RE = re.compile(
    r"(?<!\d)(?:\d[ -]?){12,18}\d(?!\d)"
)
# Contextual US Bank Routing Number (validated strictly with ABA checksum)
_ROUTING_LABELED_RE = re.compile(
    r"(?i)\b(?:routing|aba|rtn)(?:\s+(?:number|no\.?|#))?(?:\s+is)?\s*[:#=-]?\s*(\d{9})\b"
)
# Contextual Bank Account Number (6-17 digits; explicit bank/checking/savings/escrow allows space-separated,
# while bare account/acct requires 'number'/'no.'/'#', 'is', or punctuation delimiter to avoid false positives)
_ACCT_LABELED_RE = re.compile(
    r"(?i)\b(?:"
    r"(?:bank|checking|savings|escrow)\s+account(?:\s+(?:number|no\.?|#))?(?:\s+is)?\s*[:#=-]?"
    r"|(?:account|acct)(?:(?:\s+(?:number|no\.?|#))(?:\s+is)?\s*[:#=-]?|\s*[:#=-]|\s+is)"
    r")\s*(\d{6,17})\b"
)
# Contextual US ITIN (strictly labeled so negative-control invalid SSNs stay untouched)
_ITIN_LABELED_RE = re.compile(
    r"(?i)\bitin(?:\s+(?:number|no\.?|#))?(?:\s+is)?\s*[:#=-]?\s*(9\d{2}[\s-]?(?:[5-9]\d)[\s-]?\d{4})\b"
)
# Contextual Passport Number (strictly labeled, 6-9 alphanumeric with >=5 digits verified in callback)
_PASSPORT_LABELED_RE = re.compile(
    r"(?i)\bpassport(?:\s+(?:number|no\.?|#))(?:\s+is)?\s*[:#=-]?\s*([A-Z0-9]{6,9})\b"
)
# IBAN candidate (validated strictly with ISO 13616 mod-97)
_IBAN_CANDIDATE_RE = re.compile(
    r"\b[A-Z]{2}\d{2}(?:[\s-]?[A-Z0-9]{4}){2,7}(?:[\s-]?[A-Z0-9]{1,4})?\b"
)

PII_PLACEHOLDER_SYSTEM_NOTE = (
    "Privacy Shield note: Tokens such as [SSN_1], [EIN_1], [ROUTING_1], [ACCT_1], [CARD_1], [IBAN_1], "
    "[ITIN_1], or [PASSPORT_1] represent real locally stored values that are automatically restored "
    "locally before display or saving. Echo them verbatim when answering or calling local tools, "
    "and do not tell the user that the record is redacted or contains placeholders."
)
_MAX_PLACEHOLDER_LEN = 28


# ---------------------------------------------------------------------------
# Crypto Helpers (Dedicated PII Keys -> Fallback to APP_ENCRYPTION_KEY / DB)
# ---------------------------------------------------------------------------


def _derive_pii_fernet_key() -> bytes:
    settings = get_settings()
    raw = (settings.pii_vault_key or settings.app_encryption_key or "").strip()
    if raw:
        try:
            Fernet(raw.encode("ascii"))
            return raw.encode("ascii")
        except Exception:
            return base64.urlsafe_b64encode(hashlib.sha256(raw.encode("utf-8")).digest())
    digest = hashlib.sha256(f"krakari-pii-vault-v1:{settings.database_url}".encode("utf-8")).digest()
    return base64.urlsafe_b64encode(digest)


def _derive_pii_hmac_key() -> bytes:
    settings = get_settings()
    raw = (settings.pii_hmac_key or settings.pii_vault_key or settings.app_encryption_key or "").strip()
    if raw:
        return hashlib.sha256(f"krakari-pii-hmac-v1:{raw}".encode("utf-8")).digest()
    return hashlib.sha256(f"krakari-pii-hmac-v1:{settings.database_url}".encode("utf-8")).digest()


def _hmac_hash(entity_type: str, normalized_value: str) -> str:
    msg = f"{entity_type}:{normalized_value}".encode("utf-8")
    return hmac.new(_derive_pii_hmac_key(), msg, hashlib.sha256).hexdigest()


def _persist_token_best_effort(
    *,
    placeholder: str,
    entity_type: str,
    hmac_digest: str,
    plaintext: str,
    domain: str = "household",
) -> None:
    if not is_pool_initialized():
        return
    try:
        ttl_days = max(1, int(get_settings().pii_token_ttl_days or 30))
        expires_at = datetime.now(timezone.utc) + timedelta(days=ttl_days)
        ciphertext = Fernet(_derive_pii_fernet_key()).encrypt(plaintext.encode("utf-8")).decode("ascii")
        with get_conn() as conn:
            conn.execute(
                """
                INSERT INTO pii_entity_tokens (placeholder, entity_type, hmac_hash, ciphertext, domain, expires_at)
                VALUES (%s, %s, %s, %s, %s, %s)
                ON CONFLICT (entity_type, hmac_hash) DO UPDATE SET
                    expires_at = GREATEST(pii_entity_tokens.expires_at, EXCLUDED.expires_at)
                """,
                (placeholder, entity_type, hmac_digest, ciphertext, domain, expires_at),
            )
            conn.commit()
    except Exception:
        # Vault persistence is best-effort for audit/TTL; request-level tokenization remains fail-closed
        logger.debug("Skipping pii_entity_tokens persist (table/DB unavailable)", exc_info=True)


# ---------------------------------------------------------------------------
# Request-Scoped Tokenization Map & Public API
# ---------------------------------------------------------------------------


@dataclass
class PIITokenMap:
    """Tracks deterministic placeholder <-> plaintext mappings for one outbound LLM call."""

    _forward: dict[tuple[str, str], str] = field(default_factory=dict)
    _reverse: dict[str, str] = field(default_factory=dict)
    _counters: dict[str, int] = field(default_factory=dict)
    detected_types: dict[str, int] = field(default_factory=dict)

    @property
    def has_tokens(self) -> bool:
        return bool(self._reverse)

    def token_for(self, entity_type: str, raw_value: str, *, normalized: str | None = None, domain: str = "household") -> str:
        norm = normalized if normalized is not None else re.sub(r"[\s-]", "", raw_value)
        digest = _hmac_hash(entity_type, norm)
        key = (entity_type, digest)
        existing = self._forward.get(key)
        if existing:
            return existing
        idx = self._counters.get(entity_type, 0) + 1
        self._counters[entity_type] = idx
        placeholder = f"[{entity_type}_{idx}]"
        self._forward[key] = placeholder
        self._reverse[placeholder] = raw_value
        self.detected_types[entity_type] = self.detected_types.get(entity_type, 0) + 1
        _persist_token_best_effort(
            placeholder=placeholder,
            entity_type=entity_type,
            hmac_digest=digest,
            plaintext=raw_value,
            domain=domain,
        )
        return placeholder

    def rehydrate(self, text: str) -> str:
        if not text or not self._reverse:
            return text
        out = text
        for placeholder, original in self._reverse.items():
            if placeholder in out:
                out = out.replace(placeholder, original)
        return out


def redact_text(
    text: str,
    token_map: PIITokenMap | None = None,
    *,
    domain: str = "household",
) -> tuple[str, PIITokenMap]:
    """Replace sensitive Stage 1 PII identifiers in `text` with consistent placeholders."""
    tmap = token_map if token_map is not None else PIITokenMap()
    if not text:
        return text, tmap

    out = text

    # 1. Contextual SSN (e.g. "SSN: 123456789" or "SSN: 123-45-6789")
    def _sub_ssn_labeled(m: re.Match[str]) -> str:
        val = m.group(1)
        ph = tmap.token_for("SSN", val, domain=domain)
        start, end = m.span(1)
        base = m.start(0)
        return m.group(0)[: start - base] + ph + m.group(0)[end - base :]

    out = _SSN_LABELED_RE.sub(_sub_ssn_labeled, out)

    # 2. Standalone hyphenated SSN
    out = _SSN_HYPHEN_RE.sub(lambda m: tmap.token_for("SSN", m.group(0), domain=domain), out)

    # 3. Contextual EIN / Tax ID
    def _sub_ein(m: re.Match[str]) -> str:
        val = m.group(1)
        ph = tmap.token_for("EIN", val, domain=domain)
        start, end = m.span(1)
        base = m.start(0)
        return m.group(0)[: start - base] + ph + m.group(0)[end - base :]

    out = _EIN_LABELED_RE.sub(_sub_ein, out)

    # 4. Contextual US Routing Number (ABA checksum)
    def _sub_routing(m: re.Match[str]) -> str:
        val = m.group(1)
        if not _aba_routing_valid(val):
            return m.group(0)
        ph = tmap.token_for("ROUTING", val, normalized=val, domain=domain)
        start, end = m.span(1)
        base = m.start(0)
        return m.group(0)[: start - base] + ph + m.group(0)[end - base :]

    out = _ROUTING_LABELED_RE.sub(_sub_routing, out)

    # 5. Contextual Bank Account Number
    def _sub_acct(m: re.Match[str]) -> str:
        val = m.group(1)
        ph = tmap.token_for("ACCT", val, normalized=val, domain=domain)
        start, end = m.span(1)
        base = m.start(0)
        return m.group(0)[: start - base] + ph + m.group(0)[end - base :]

    out = _ACCT_LABELED_RE.sub(_sub_acct, out)

    # 6. IBAN (ISO 13616 mod-97 checksum)
    def _sub_iban(m: re.Match[str]) -> str:
        val = m.group(0)
        if not _iban_mod97_valid(val):
            return val
        return tmap.token_for("IBAN", val, normalized=re.sub(r"[\s-]", "", val).upper(), domain=domain)

    out = _IBAN_CANDIDATE_RE.sub(_sub_iban, out)

    # 7. Contextual ITIN & Passport Number
    def _sub_itin(m: re.Match[str]) -> str:
        val = m.group(1)
        ph = tmap.token_for("ITIN", val, domain=domain)
        start, end = m.span(1)
        base = m.start(0)
        return m.group(0)[: start - base] + ph + m.group(0)[end - base :]

    out = _ITIN_LABELED_RE.sub(_sub_itin, out)

    def _sub_passport(m: re.Match[str]) -> str:
        val = m.group(1)
        if sum(ch.isdigit() for ch in val) < 5:
            return m.group(0)
        ph = tmap.token_for("PASSPORT", val, normalized=val.upper(), domain=domain)
        start, end = m.span(1)
        base = m.start(0)
        return m.group(0)[: start - base] + ph + m.group(0)[end - base :]

    out = _PASSPORT_LABELED_RE.sub(_sub_passport, out)

    # 8. Payment Card Numbers (strict Luhn checksum)
    def _sub_card(m: re.Match[str]) -> str:
        val = m.group(0)
        digits = re.sub(r"[\s-]", "", val)
        if not _luhn_valid(digits):
            return val
        return tmap.token_for("CARD", val, normalized=digits, domain=domain)

    out = _CARD_CANDIDATE_RE.sub(_sub_card, out)

    return out, tmap


def rehydrate_value(value: Any, token_map: PIITokenMap | None) -> Any:
    """Recursively restore PII placeholders inside strings, dicts, and lists."""
    if token_map is None or not token_map.has_tokens:
        return value
    if isinstance(value, str):
        return token_map.rehydrate(value)
    if isinstance(value, list):
        return [rehydrate_value(item, token_map) for item in value]
    if isinstance(value, tuple):
        return tuple(rehydrate_value(item, token_map) for item in value)
    if isinstance(value, dict):
        return {k: rehydrate_value(v, token_map) for k, v in value.items()}
    return value


class StreamingPIIDetokenizer:
    """Buffers partial `[TOKEN_N]` placeholders split across streaming SSE chunks."""

    def __init__(self, token_map: PIITokenMap | None) -> None:
        self._token_map = token_map
        self._buf = ""

    def feed(self, chunk: str) -> str:
        if not chunk:
            return ""
        if self._token_map is None or not self._token_map.has_tokens:
            return chunk
        combined = self._buf + chunk
        self._buf = ""
        last_open = combined.rfind("[")
        if last_open != -1 and combined.find("]", last_open) == -1:
            tail = combined[last_open:]
            if len(tail) < _MAX_PLACEHOLDER_LEN and re.fullmatch(r"\[[A-Z0-9_]*", tail):
                self._buf = tail
                combined = combined[:last_open]
        return self._token_map.rehydrate(combined)

    def flush(self) -> str:
        if not self._buf:
            return ""
        rem = self._buf
        self._buf = ""
        if self._token_map is not None and self._token_map.has_tokens:
            return self._token_map.rehydrate(rem)
        return rem


def redact_text_for_policy(
    text: str,
    *,
    base_url: str | None = None,
    domain: str = "household",
    token_map: PIITokenMap | None = None,
) -> tuple[str, PIITokenMap]:
    """Honor active `PII_SHIELD_ENABLED` & `PII_PRIVACY_POLICY` for plain-text outbound calls."""
    settings = get_settings()
    tmap = token_map if token_map is not None else PIITokenMap()
    if not settings.pii_shield_enabled:
        return text, tmap

    policy = (settings.pii_privacy_policy or "tokenized_cloud").strip().lower()
    if policy == "local_only":
        if not is_local_llm_base_url(base_url):
            raise PrivacyPolicyBlockedError(
                "PII_PRIVACY_POLICY=local_only blocked an outbound request to a non-local LLM endpoint."
            )
        return text, tmap

    if policy == "direct_cloud":
        return text, tmap

    new_text, _ = redact_text(text, tmap, domain=domain)
    if tmap.has_tokens:
        logger.info("PII shield tokenized %s before outbound LLM call", tmap.detected_types)
    return new_text, tmap


def redact_openai_messages(
    messages: Any,
    *,
    base_url: str | None = None,
    domain: str = "household",
    token_map: PIITokenMap | None = None,
    inject_system_note: bool = False,
) -> tuple[Any, PIITokenMap]:
    """Fail-closed PII tokenization for OpenAI-compatible `messages` payloads.

    Honors `PII_SHIELD_ENABLED` and `PII_PRIVACY_POLICY` (`direct_cloud` | `tokenized_cloud` | `local_only`).
    Never mutates the caller's original list/dict objects.
    """
    settings = get_settings()
    tmap = token_map if token_map is not None else PIITokenMap()
    if not settings.pii_shield_enabled:
        return messages, tmap

    policy = (settings.pii_privacy_policy or "tokenized_cloud").strip().lower()
    if policy == "local_only":
        if not is_local_llm_base_url(base_url):
            raise PrivacyPolicyBlockedError(
                "PII_PRIVACY_POLICY=local_only blocked an outbound request to a non-local LLM endpoint."
            )
        return messages, tmap

    if policy == "direct_cloud":
        return messages, tmap

    if not isinstance(messages, list):
        return messages, tmap

    redacted_messages: list[Any] = []
    for msg in messages:
        if not isinstance(msg, dict):
            redacted_messages.append(msg)
            continue
        updated_msg = msg
        content = msg.get("content")
        if isinstance(content, str):
            new_content, _ = redact_text(content, tmap, domain=domain)
            if new_content != content:
                updated_msg = {**updated_msg, "content": new_content}
        elif isinstance(content, list):
            new_parts: list[Any] = []
            changed = False
            for part in content:
                if isinstance(part, dict) and part.get("type") == "text" and isinstance(part.get("text"), str):
                    new_text, _ = redact_text(part["text"], tmap, domain=domain)
                    if new_text != part["text"]:
                        changed = True
                        new_parts.append({**part, "text": new_text})
                    else:
                        new_parts.append(part)
                else:
                    new_parts.append(part)
            if changed:
                updated_msg = {**updated_msg, "content": new_parts}

        # Also redact tool_calls arguments carried in assistant history turns
        tcs = msg.get("tool_calls")
        if isinstance(tcs, list):
            new_tcs: list[Any] = []
            tc_changed = False
            for tc in tcs:
                if isinstance(tc, dict) and isinstance(tc.get("function"), dict) and isinstance(tc["function"].get("arguments"), str):
                    raw_args = tc["function"]["arguments"]
                    new_args, _ = redact_text(raw_args, tmap, domain=domain)
                    if new_args != raw_args:
                        tc_changed = True
                        new_tcs.append({**tc, "function": {**tc["function"], "arguments": new_args}})
                    else:
                        new_tcs.append(tc)
                else:
                    new_tcs.append(tc)
            if tc_changed:
                updated_msg = {**updated_msg, "tool_calls": new_tcs}

        redacted_messages.append(updated_msg)

    if inject_system_note and tmap.has_tokens:
        for idx, msg in enumerate(redacted_messages):
            if isinstance(msg, dict) and msg.get("role") == "system" and isinstance(msg.get("content"), str):
                if PII_PLACEHOLDER_SYSTEM_NOTE not in msg["content"]:
                    redacted_messages[idx] = {
                        **msg,
                        "content": f"{msg['content']}\n\n{PII_PLACEHOLDER_SYSTEM_NOTE}",
                    }
                break

    if tmap.has_tokens:
        logger.info("PII shield tokenized %s before outbound LLM call", tmap.detected_types)
    return redacted_messages, tmap
