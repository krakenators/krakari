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


def test_strict_single_auth_mode_enforces_cloudflare_only_and_proxy_only(monkeypatch):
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

    monkeypatch.setenv("CF_ACCESS_TEAM_DOMAIN", "krakenators.cloudflareaccess.com")
    monkeypatch.setenv("CF_ACCESS_AUD", "aud-prod-123")
    monkeypatch.setenv("CF_ACCESS_EMAIL_MAP", "sam@example.com=Sam")

    try:
        # --- AUTH_MODE=cloudflare: ONLY accepts valid RS256 Cloudflare JWTs ---
        monkeypatch.setenv("AUTH_MODE", "cloudflare")
        get_settings.cache_clear()

        with patch("app.services.cloudflare_access._fetch_jwks", return_value=[jwk]):
            ctx = get_user_context(request=None, remote_user=None, remote_groups=None, cf_access_jwt=token, cf_authorization=None, x_family_user=None, fb_session=None)
        assert ctx.username == "Sam"
        assert ctx.auth_mode == "cloudflare"

        # Forged Remote-User without Cloudflare JWT -> MUST fail closed 401!
        with pytest.raises(HTTPException) as exc_info:
            get_user_context(request=None, remote_user="Alex", remote_groups="admins", cf_access_jwt=None, cf_authorization=None, x_family_user=None, fb_session=None)
        assert exc_info.value.status_code == 401

        # Invalid Cloudflare JWT even with Remote-User present -> MUST fail closed 401!
        with patch("app.services.cloudflare_access._fetch_jwks", return_value=[jwk]):
            with pytest.raises(HTTPException) as exc_info:
                get_user_context(request=None, remote_user="Alex", remote_groups=None, cf_access_jwt="bad.jwt.value", cf_authorization=None, x_family_user=None, fb_session=None)
        assert exc_info.value.status_code == 401

        # --- AUTH_MODE=proxy: ONLY accepts Remote-User, ignores Cloudflare JWT ---
        monkeypatch.setenv("AUTH_MODE", "proxy")
        get_settings.cache_clear()

        # Cloudflare JWT alone without Remote-User -> MUST fail closed 401!
        with patch("app.services.cloudflare_access._fetch_jwks", return_value=[jwk]):
            with pytest.raises(HTTPException) as exc_info:
                get_user_context(request=None, remote_user=None, remote_groups=None, cf_access_jwt=token, cf_authorization=None, x_family_user=None, fb_session=None)
        assert exc_info.value.status_code == 401

        # Remote-User in proxy mode succeeds normally
        lan_ctx = get_user_context(request=None, remote_user="Alex", remote_groups="admins,parents", cf_access_jwt=None, cf_authorization=None, x_family_user=None, fb_session=None)
        assert lan_ctx.username == "Alex"
        assert lan_ctx.auth_mode == "proxy"
        assert lan_ctx.is_admin is True
    finally:
        get_settings.cache_clear()


def test_config_and_auth_status_report_cloudflare_mode(monkeypatch):
    from app.auth import UserContext
    from app.routers.auth_routes import api_auth_status
    from app.routers.events import get_config

    monkeypatch.setenv("AUTH_MODE", "cloudflare")
    monkeypatch.setenv("AUTH_LOGOUT_URL", "https://app.krakari.test/cdn-cgi/access/logout")
    get_settings.cache_clear()
    try:
        status = api_auth_status(fb_session=None)
        assert status["auth_mode"] == "cloudflare"
        assert status["authenticated"] is True

        user = UserContext(username="Alex", circles=["household", "admins"], is_admin=True, auth_mode="cloudflare")
        with patch("app.routers.events.get_household_config", return_value={"circles": ["household"], "domain_policies": {}}):
            with patch("app.routers.events.list_active_profile_names", return_value=["Alex", "Sam"]):
                cfg = get_config(user=user)
        assert cfg.auth_mode == "cloudflare"
        assert cfg.current_user == "Alex"
        assert cfg.logout_url == "https://app.krakari.test/cdn-cgi/access/logout"
    finally:
        get_settings.cache_clear()
