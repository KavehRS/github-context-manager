"""GitHub App authentication: App JWTs and least-privilege installation access tokens."""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from datetime import datetime

import jwt
import requests

from gcm.errors import CredentialsError, GitHubAPIError
from gcm.github.client import GitHubClient

# Installation tokens are always requested with exactly these permissions.
TOKEN_PERMISSIONS = {"contents": "write", "metadata": "read"}


@dataclass
class InstallationToken:
    token: str
    expires_at: float
    installation_id: int

    def valid(self, margin: float = 300) -> bool:
        return time.time() < self.expires_at - margin


class GitHubAppAuth:
    def __init__(self, app_id: str, private_key: str, *, api_url: str = "https://api.github.com",
                 session: requests.Session | None = None):
        if not app_id or not private_key:
            raise CredentialsError("GitHub App ID and private key are required")
        if "PRIVATE KEY" not in private_key:
            raise CredentialsError("GCM_APP_PRIVATE_KEY does not look like a PEM private key")
        self.app_id = str(app_id)
        self._private_key = private_key
        self.api_url = api_url
        self.session = session or requests.Session()
        self._tokens: dict[int, InstallationToken] = {}
        self._lock = threading.Lock()
        self.app_client = GitHubClient(self.jwt, api_url=api_url, session=self.session, auth_scheme="Bearer")

    def jwt(self) -> str:
        now = int(time.time())
        payload = {"iat": now - 60, "exp": now + 540, "iss": self.app_id}
        try:
            return jwt.encode(payload, self._private_key, algorithm="RS256")
        except (ValueError, TypeError, jwt.exceptions.PyJWTError) as exc:
            raise CredentialsError("GCM_APP_PRIVATE_KEY could not be loaded as an RSA private key") from exc

    def get_app(self) -> dict:
        return self.app_client.get("/app")

    def list_installations(self) -> list[dict]:
        return list(self.app_client.paginate("/app/installations"))

    def repo_installation_id(self, owner: str, repo: str) -> int:
        return int(self.app_client.get(f"/repos/{owner}/{repo}/installation")["id"])

    def installation_token(self, installation_id: int) -> str:
        with self._lock:
            cached = self._tokens.get(installation_id)
            if cached and cached.valid():
                return cached.token
            data = self.app_client.post(
                f"/app/installations/{installation_id}/access_tokens", json={"permissions": TOKEN_PERMISSIONS}
            )
            token = data.get("token")
            if not token:
                raise GitHubAPIError(f"No token returned for installation {installation_id}")
            expires = datetime.fromisoformat(data["expires_at"].replace("Z", "+00:00")).timestamp()
            self._tokens[installation_id] = InstallationToken(token, expires, installation_id)
            return token

    def installation_client(self, installation_id: int) -> GitHubClient:
        return GitHubClient(
            lambda: self.installation_token(installation_id), api_url=self.api_url, session=self.session
        )

    def known_tokens(self) -> list[str]:
        return [t.token for t in self._tokens.values()]
