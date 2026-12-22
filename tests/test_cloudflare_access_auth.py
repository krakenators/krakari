"""Unit tests for Cloudflare Access Zero Trust JWT (`Cf-Access-Jwt-Assertion`) authentication."""

from __future__ import annotations

import base64
import json
import time
from unittest.mock import patch

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from fastapi import HTTPException

from app.auth import get_user_context
from app.config import get_settings
from app.services import cloudflare_access


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _make_rsa_key_and_jwk(kid: str = "test-kid-1"):
    priv = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pub_nums = priv.public_key().public_numbers()
    n_bytes = pub_nums.n.to_bytes((pub_nums.n.bit_length() + 7) // 8, "big")
    e_bytes = pub_nums.e.to_bytes((pub_nums.e.bit_length() + 7) // 8, "big")
    jwk = {"kty": "RSA", "kid": kid, "alg": "RS256", "use": "sig", "n": _b64url(n_bytes), "e": _b64url(e_bytes)}
    return priv, jwk


def _sign_jwt(priv, claims: dict, *, kid: str = "test-kid-1", alg: str = "RS256") -> str:
    header = {"alg": alg, "typ": "JWT", "kid": kid}
    h_b64 = _b64url(json.dumps(header, separators=(",", ":")).encode("utf-8"))
    p_b64 = _b64url(json.dumps(claims, separators=(",", ":")).encode("utf-8"))
    signing_input = f"{h_b64}.{p_b64}".encode("ascii")
    sig = priv.sign(signing_input, padding.PKCS1v15(), hashes.SHA256())
    return f"{h_b64}.{p_b64}.{_b64url(sig)}"


def test_verify_valid_rs256_jwt_and_email_mapping():
    priv, jwk = _make_rsa_key_and_jwk()
    now = time.time()
    token = _sign_jwt(
        priv,
        {
            "iss": "https://krakenators.cloudflareaccess.com",
            "aud": ["aud-prod-123"],
            "email": "alex.demo@example.com",
            "exp": int(now + 600),
            "iat": int(now - 5),
        },
    )

    claims = cloudflare_access.verify_cloudflare_access_jwt(
        token,
        team_domain="https://krakenators.cloudflareaccess.com/",
        allowed_auds={"aud-prod-123", "aud-dev-456"},
        jwks_override=[jwk],
        now_ts=now,
    )
    assert claims["email"] == "alex.demo@example.com"
    assert cloudflare_access.resolve_cloudflare_username(claims, "alex.demo@example.com=Alex") == "Alex"
    assert cloudflare_access.resolve_cloudflare_username(claims, "") == "alex.demo"


def test_rejects_expired_wrong_aud_wrong_iss_and_bad_signature():
    priv, jwk = _make_rsa_key_and_jwk()
    other_priv, _ = _make_rsa_key_and_jwk("test-kid-1")
    now = time.time()

    base = {
        "iss": "https://krakenators.cloudflareaccess.com",
        "aud": ["aud-prod-123"],
        "email": "alex@example.com",
        "exp": int(now + 600),
    }

    # Wrong signature
    bad_sig_token = _sign_jwt(other_priv, base)
    with pytest.raises(cloudflare_access.CloudflareAccessError, match="signature"):
        cloudflare_access.verify_cloudflare_access_jwt(
            bad_sig_token, team_domain="krakenators.cloudflareaccess.com", allowed_auds={"aud-prod-123"}, jwks_override=[jwk], now_ts=now
        )

    # Expired token
    expired_token = _sign_jwt(priv, {**base, "exp": int(now - 120)})
    with pytest.raises(cloudflare_access.CloudflareAccessError, match="expired"):
        cloudflare_access.verify_cloudflare_access_jwt(
            expired_token, team_domain="krakenators.cloudflareaccess.com", allowed_auds={"aud-prod-123"}, jwks_override=[jwk], now_ts=now
        )

    # Wrong audience
    wrong_aud_token = _sign_jwt(priv, {**base, "aud": ["aud-other"]})
    with pytest.raises(cloudflare_access.CloudflareAccessError, match="audience"):
        cloudflare_access.verify_cloudflare_access_jwt(
            wrong_aud_token, team_domain="krakenators.cloudflareaccess.com", allowed_auds={"aud-prod-123"}, jwks_override=[jwk], now_ts=now
        )

    # Wrong issuer
    wrong_iss_token = _sign_jwt(priv, {**base, "iss": "https://evil.cloudflareaccess.com"})
    with pytest.raises(cloudflare_access.CloudflareAccessError, match="issuer"):
        cloudflare_access.verify_cloudflare_access_jwt(
            wrong_iss_token, team_domain="krakenators.cloudflareaccess.com", allowed_auds={"aud-prod-123"}, jwks_override=[jwk], now_ts=now
        )

    # Algorithm confusion (`none`)
    none_alg_token = _sign_jwt(priv, base, alg="none")
    with pytest.raises(cloudflare_access.CloudflareAccessError, match="algorithm"):
        cloudflare_access.verify_cloudflare_access_jwt(
            none_alg_token, team_domain="krakenators.cloudflareaccess.com", allowed_auds={"aud-prod-123"}, jwks_override=[jwk], now_ts=now
        )


def test_dual_path_proxy_mode_accepts_cloudflare_jwt_and_falls_back_to_authelia(monkeypatch):
    priv, jwk = _make_rsa_key_and_jwk()
    now = time.time()
    token = _sign_jwt(
        priv,
        {
            "iss": "https://krakenators.cloudflareaccess.com",
            "aud": ["aud-prod-123"],
            "email": "sam@example.com",
            "exp": int(now + 600),
        },
    )

    monkeypatch.setenv("AUTH_MODE", "proxy")
    monkeypatch.setenv("CF_ACCESS_TEAM_DOMAIN", "krakenators.cloudflareaccess.com")
    monkeypatch.setenv("CF_ACCESS_AUD", "aud-prod-123")
    monkeypatch.setenv("CF_ACCESS_EMAIL_MAP", "sam@example.com=Sam")
    get_settings.cache_clear()

    try:
        # 1. External Cloudflare Tunnel request with valid Cf-Access-Jwt-Assertion -> zero double-login!
        with patch("app.services.cloudflare_access._fetch_jwks", return_value=[jwk]):
            ctx = get_user_context(request=None, remote_user=None, remote_groups=None, cf_access_jwt=token, cf_authorization=None, x_family_user=None, fb_session=None)
        assert ctx.username == "Sam"
        assert ctx.auth_mode == "cloudflare"

        # 2. External request with spoofed/invalid Cf-Access-Jwt-Assertion -> fail closed 401!
        with patch("app.services.cloudflare_access._fetch_jwks", return_value=[jwk]):
            with pytest.raises(HTTPException) as exc_info:
                get_user_context(request=None, remote_user="Alex", remote_groups=None, cf_access_jwt="bad.jwt.value", cf_authorization=None, x_family_user=None, fb_session=None)
        assert exc_info.value.status_code == 401

        # 3. LAN Authelia request without Cf-Access-Jwt-Assertion -> falls through to Remote-User cleanly!
        lan_ctx = get_user_context(request=None, remote_user="Alex", remote_groups="admins,parents", cf_access_jwt=None, cf_authorization=None, x_family_user=None, fb_session=None)
        assert lan_ctx.username == "Alex"
        assert lan_ctx.auth_mode == "proxy"
        assert lan_ctx.is_admin is True
    finally:
        get_settings.cache_clear()
