"""Mocked tests for GitHub App RS256 JWT minting and installation token management."""

from __future__ import annotations

import base64
from datetime import UTC, datetime, timedelta

import httpx
import jwt
import pytest

from github_context_manager.github.auth import GitHubAppAuth, GitHubAuthError


def test_jwt_minting_and_signature_verification(test_rsa_keypair: tuple[str, str]) -> None:
    private_pem, public_pem = test_rsa_keypair
    auth = GitHubAppAuth(app_id="123456", private_key=private_pem, installation_id=999)

    token = auth.create_app_jwt(now_epoch=1_700_000_000)
    decoded = jwt.decode(token, public_pem, algorithms=["RS256"], options={"verify_exp": False})
    assert decoded["iss"] == "123456"
    assert decoded["iat"] == 1_700_000_000 - 60
    assert decoded["exp"] == 1_700_000_000 + 540


def test_base64_encoded_private_key_supported(test_rsa_keypair: tuple[str, str]) -> None:
    private_pem, public_pem = test_rsa_keypair
    b64_key = base64.b64encode(private_pem.encode("utf-8")).decode("ascii")
    auth = GitHubAppAuth(app_id="42", private_key=b64_key, installation_id=77)
    token = auth.create_app_jwt(now_epoch=1_700_000_000)
    decoded = jwt.decode(token, public_pem, algorithms=["RS256"], options={"verify_exp": False})
    assert decoded["iss"] == "42"


def test_installation_token_exchange_and_caching(test_rsa_keypair: tuple[str, str]) -> None:
    private_pem, _ = test_rsa_keypair
    calls = {"token_posts": 0}
    expires_at = (datetime.now(UTC) + timedelta(hours=1)).isoformat().replace("+00:00", "Z")

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/app/installations/555/access_tokens" and request.method == "POST":
            calls["token_posts"] += 1
            assert request.headers["Authorization"].startswith("Bearer ")
            return httpx.Response(
                201,
                json={
                    "token": f"ghs_mock_token_{calls['token_posts']}",
                    "expires_at": expires_at,
                    "permissions": {"metadata": "read", "contents": "write"},
                },
            )
        return httpx.Response(404)

    http = httpx.Client(base_url="https://api.github.com", transport=httpx.MockTransport(handler))
    auth = GitHubAppAuth(
        app_id="101",
        private_key=private_pem,
        installation_id=555,
        http_client=http,
    )

    t1 = auth.get_installation_token()
    t2 = auth.get_installation_token()
    assert t1 == "ghs_mock_token_1"
    assert t2 == "ghs_mock_token_1"
    assert calls["token_posts"] == 1
    assert auth.get_cached_permissions(555) == {"metadata": "read", "contents": "write"}

    t3 = auth.get_installation_token(force_refresh=True)
    assert t3 == "ghs_mock_token_2"
    assert calls["token_posts"] == 2


def test_missing_credentials_raise_auth_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GITHUB_APP_ID", raising=False)
    monkeypatch.delenv("GITHUB_APP_PRIVATE_KEY", raising=False)
    monkeypatch.delenv("GITHUB_APP_PRIVATE_KEY_PATH", raising=False)
    with pytest.raises(GitHubAuthError):
        GitHubAppAuth()
