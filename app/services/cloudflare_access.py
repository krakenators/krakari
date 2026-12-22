"""Cloudflare Access Zero Trust JWT (`Cf-Access-Jwt-Assertion`) verification.

Verifies RS256-signed JWTs issued by Cloudflare Access against the team's JWKS endpoint
(`https://<team_domain>/cdn-cgi/access/certs`) using `cryptography` (zero extra deps).
"""

from __future__ import annotations

import base64
import json
import logging
import threading
import time
from typing import Any

import httpx
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa

logger = logging.getLogger(__name__)

_JWKS_CACHE_TTL_SECONDS = 3600
_CLOCK_SKEW_SECONDS = 30
_JWKS_LOCK = threading.Lock()
_JWKS_CACHE: dict[str, tuple[float, list[dict[str, Any]]]] = {}


class CloudflareAccessError(ValueError):
    """Raised when a Cloudflare Access JWT is malformed, expired, or fails signature/claim checks."""


def normalize_team_domain(raw: str | None) -> str:
    val = (raw or "").strip().lower()
    for prefix in ("https://", "http://"):
        if val.startswith(prefix):
            val = val[len(prefix) :]
    return val.rstrip("/")


def parse_csv_set(raw: str | None) -> set[str]:
    return {item.strip() for item in (raw or "").split(",") if item.strip()}


def parse_email_map(raw: str | None) -> dict[str, str]:
    """Parse `alice@example.com=Alex,bob@example.com=Sam` into lowercase email -> username."""
    out: dict[str, str] = {}
    for entry in (raw or "").split(","):
        part = entry.strip()
        if "=" not in part:
            continue
        email, uname = part.split("=", 1)
        clean_email = email.strip().lower()
        clean_uname = uname.strip()
        if clean_email and clean_uname:
            out[clean_email] = clean_uname
    return out


def _b64url_decode(segment: str) -> bytes:
    pad = "=" * ((4 - len(segment) % 4) % 4)
    try:
        return base64.urlsafe_b64decode(segment + pad)
    except Exception as exc:
        raise CloudflareAccessError("Malformed base64url segment in Cloudflare Access JWT.") from exc


def _jwk_to_rsa_public_key(jwk: dict[str, Any]) -> rsa.RSAPublicKey:
    if jwk.get("kty") != "RSA" or not jwk.get("n") or not jwk.get("e"):
        raise CloudflareAccessError("Unsupported JWK key type in Cloudflare Access certs.")
    n = int.from_bytes(_b64url_decode(str(jwk["n"])), "big")
    e = int.from_bytes(_b64url_decode(str(jwk["e"])), "big")
    return rsa.RSAPublicNumbers(e=e, n=n).public_key()


def _fetch_jwks(team_domain: str, *, force_refresh: bool = False) -> list[dict[str, Any]]:
    now = time.monotonic()
    if not force_refresh:
        with _JWKS_LOCK:
            cached = _JWKS_CACHE.get(team_domain)
            if cached and (now - cached[0]) < _JWKS_CACHE_TTL_SECONDS:
                return cached[1]

    certs_url = f"https://{team_domain}/cdn-cgi/access/certs"
    try:
        resp = httpx.get(certs_url, timeout=8.0, follow_redirects=False)
        resp.raise_for_status()
        payload = resp.json()
    except Exception as exc:
        logger.warning("Failed to fetch Cloudflare Access JWKS (%s)", type(exc).__name__)
        raise CloudflareAccessError("Unable to fetch Cloudflare Access signing certificates.") from exc

    keys = payload.get("keys")
    if not isinstance(keys, list) or not keys:
        raise CloudflareAccessError("Cloudflare Access JWKS response contained no signing keys.")

    with _JWKS_LOCK:
        _JWKS_CACHE[team_domain] = (now, keys)
    return keys


def clear_jwks_cache() -> None:
    with _JWKS_LOCK:
        _JWKS_CACHE.clear()


def verify_cloudflare_access_jwt(
    token: str,
    *,
    team_domain: str,
    allowed_auds: set[str],
    jwks_override: list[dict[str, Any]] | None = None,
    now_ts: float | None = None,
) -> dict[str, Any]:
    """Cryptographically verify a Cloudflare Access RS256 JWT and return its claims."""
    clean_domain = normalize_team_domain(team_domain)
    if not clean_domain or not allowed_auds:
        raise CloudflareAccessError("Cloudflare Access verification is not configured.")

    parts = (token or "").strip().split(".")
    if len(parts) != 3:
        raise CloudflareAccessError("Invalid Cloudflare Access JWT structure.")

    header_b64, payload_b64, sig_b64 = parts
    try:
        header = json.loads(_b64url_decode(header_b64).decode("utf-8"))
        claims = json.loads(_b64url_decode(payload_b64).decode("utf-8"))
    except CloudflareAccessError:
        raise
    except Exception as exc:
        raise CloudflareAccessError("Malformed JSON in Cloudflare Access JWT.") from exc

    if not isinstance(header, dict) or not isinstance(claims, dict):
        raise CloudflareAccessError("Invalid Cloudflare Access JWT payload.")

    if header.get("alg") != "RS256":
        raise CloudflareAccessError(f"Unsupported Cloudflare Access JWT algorithm: {header.get('alg')!r}")

    kid = header.get("kid")
    keys = jwks_override if jwks_override is not None else _fetch_jwks(clean_domain, force_refresh=False)
    matching_keys = [k for k in keys if (not kid or k.get("kid") == kid)]
    if not matching_keys and jwks_override is None:
        # One-shot refresh to handle Cloudflare key rotation cleanly
        keys = _fetch_jwks(clean_domain, force_refresh=True)
        matching_keys = [k for k in keys if (not kid or k.get("kid") == kid)]
    if not matching_keys:
        raise CloudflareAccessError("No matching Cloudflare Access signing key found for JWT kid.")

    signing_input = f"{header_b64}.{payload_b64}".encode("ascii")
    signature = _b64url_decode(sig_b64)

    verified = False
    for jwk in matching_keys:
        try:
            pub_key = _jwk_to_rsa_public_key(jwk)
            pub_key.verify(signature, signing_input, padding.PKCS1v15(), hashes.SHA256())
            verified = True
            break
        except (InvalidSignature, CloudflareAccessError):
            continue
    if not verified:
        raise CloudflareAccessError("Cloudflare Access JWT signature verification failed.")

    # Verify issuer (`iss`)
    expected_iss = f"https://{clean_domain}"
    iss = str(claims.get("iss") or "").rstrip("/")
    if iss != expected_iss:
        raise CloudflareAccessError("Cloudflare Access JWT issuer mismatch.")

    # Verify audience (`aud` may be a string or list of strings)
    raw_aud = claims.get("aud")
    token_auds = {str(a).strip() for a in raw_aud} if isinstance(raw_aud, list) else {str(raw_aud or "").strip()}
    if not (token_auds & allowed_auds):
        raise CloudflareAccessError("Cloudflare Access JWT audience mismatch.")

    # Verify timestamps (`exp`, `nbf`)
    now = float(now_ts if now_ts is not None else time.time())
    exp = claims.get("exp")
    if not isinstance(exp, (int, float)) or now > float(exp) + _CLOCK_SKEW_SECONDS:
        raise CloudflareAccessError("Cloudflare Access JWT has expired.")
    nbf = claims.get("nbf")
    if isinstance(nbf, (int, float)) and now + _CLOCK_SKEW_SECONDS < float(nbf):
        raise CloudflareAccessError("Cloudflare Access JWT is not yet valid.")

    return claims


def resolve_cloudflare_username(claims: dict[str, Any], email_map_csv: str = "") -> str:
    """Resolve a household username from verified Cloudflare Access JWT claims."""
    email = str(claims.get("email") or "").strip().lower()
    if not email:
        raise CloudflareAccessError("Cloudflare Access JWT is missing an email claim.")
    mapping = parse_email_map(email_map_csv)
    if email in mapping:
        return mapping[email]
    local_part = email.split("@", 1)[0].strip()
    if not local_part:
        raise CloudflareAccessError("Unable to derive username from Cloudflare Access email.")
    return local_part
