"""GitHub App RS256 JWT minting and installation access token management."""

from __future__ import annotations

import base64
import os
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx
import jwt


class GitHubAuthError(RuntimeError):
    """Raised when GitHub App credentials are missing, malformed, or rejected."""


@dataclass
class _CachedInstallationToken:
    token: str
    expires_at_epoch: float
    permissions: dict[str, str]


def _load_private_key_pem(
    private_key: str | None = None,
    private_key_path: str | Path | None = None,
) -> str:
    """Resolve a PEM private key from direct value, base64 value, or file path."""
    raw = private_key
    if raw is None:
        raw = os.environ.get("GITHUB_APP_PRIVATE_KEY", "").strip()
    if not raw:
        key_path = private_key_path or os.environ.get("GITHUB_APP_PRIVATE_KEY_PATH", "").strip()
        if key_path:
            path = Path(key_path)
            if not path.exists():
                raise GitHubAuthError(f"GITHUB_APP_PRIVATE_KEY_PATH does not exist: {path}")
            raw = path.read_text(encoding="utf-8").strip()

    if not raw:
        raise GitHubAuthError(
            "GitHub App private key is required via GITHUB_APP_PRIVATE_KEY or GITHUB_APP_PRIVATE_KEY_PATH."
        )

    # Support literal `\n` escaped keys stored in CI secrets.
    if "\\n" in raw and "-----BEGIN" in raw:
        raw = raw.replace("\\n", "\n")

    if "-----BEGIN" in raw:
        return raw

    # Support base64-encoded PEM keys.
    try:
        decoded = base64.b64decode(raw, validate=True).decode("utf-8").strip()
    except Exception as exc:  # noqa: BLE001
        raise GitHubAuthError(
            "GITHUB_APP_PRIVATE_KEY must be a valid PEM private key or base64-encoded PEM."
        ) from exc

    if "-----BEGIN" not in decoded:
        raise GitHubAuthError("Decoded GITHUB_APP_PRIVATE_KEY does not contain a PEM header.")
    return decoded


class GitHubAppAuth:
    """Authenticates as a GitHub App and manages short-lived installation access tokens."""

    def __init__(
        self,
        *,
        app_id: str | int | None = None,
        private_key: str | None = None,
        private_key_path: str | Path | None = None,
        installation_id: int | None = None,
        api_base_url: str = "https://api.github.com",
        api_version: str = "2022-11-28",
        timeout_seconds: float = 30.0,
        http_client: httpx.Client | None = None,
    ) -> None:
        resolved_app_id = (
            str(app_id).strip() if app_id is not None else os.environ.get("GITHUB_APP_ID", "").strip()
        )
        if not resolved_app_id:
            raise GitHubAuthError("GITHUB_APP_ID environment variable is required.")

        self._app_id = resolved_app_id
        self._private_key_pem = _load_private_key_pem(
            private_key=private_key,
            private_key_path=private_key_path,
        )

        env_inst_id = os.environ.get("GITHUB_INSTALLATION_ID", "").strip()
        if installation_id is not None:
            self._default_installation_id: int | None = int(installation_id)
        elif env_inst_id:
            try:
                self._default_installation_id = int(env_inst_id)
            except ValueError as exc:
                raise GitHubAuthError("GITHUB_INSTALLATION_ID must be an integer.") from exc
        else:
            self._default_installation_id = None

        self._api_base_url = api_base_url.rstrip("/")
        self._api_version = api_version
        self._owns_client = http_client is None
        self._http = http_client or httpx.Client(
            base_url=self._api_base_url,
            timeout=timeout_seconds,
            headers={
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": self._api_version,
                "User-Agent": "github-context-manager/0.1.0",
            },
        )
        self._token_cache: dict[int, _CachedInstallationToken] = {}

    def close(self) -> None:
        if self._owns_client:
            self._http.close()

    @property
    def app_id(self) -> str:
        return self._app_id

    @property
    def default_installation_id(self) -> int | None:
        return self._default_installation_id

    def create_app_jwt(self, now_epoch: int | None = None) -> str:
        """Mint a short-lived RS256 JWT (9-minute lifetime) for GitHub App endpoints."""
        now = int(time.time()) if now_epoch is None else int(now_epoch)
        payload: dict[str, Any] = {
            "iat": now - 60,
            "exp": now + 540,
            "iss": self._app_id,
        }
        try:
            token = jwt.encode(payload, self._private_key_pem, algorithm="RS256")
        except Exception as exc:  # noqa: BLE001
            raise GitHubAuthError(f"Failed to sign GitHub App JWT: {exc}") from exc
        return str(token)

    def _app_headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.create_app_jwt()}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": self._api_version,
        }

    def get_app_info(self) -> dict[str, Any]:
        """Fetch authenticated GitHub App metadata (`GET /app`)."""
        resp = self._http.get("/app", headers=self._app_headers())
        if resp.status_code != 200:
            raise GitHubAuthError(
                f"Failed to authenticate GitHub App (HTTP {resp.status_code}). "
                "Verify GITHUB_APP_ID and GITHUB_APP_PRIVATE_KEY."
            )
        data = resp.json()
        if not isinstance(data, dict):
            raise GitHubAuthError("Unexpected response format from GET /app.")
        return data

    def list_installations(self) -> list[dict[str, Any]]:
        """List all installations authorized for this GitHub App."""
        installations: list[dict[str, Any]] = []
        page = 1
        while True:
            resp = self._http.get(
                "/app/installations",
                params={"per_page": 100, "page": page},
                headers=self._app_headers(),
            )
            if resp.status_code != 200:
                raise GitHubAuthError(f"Failed to list GitHub App installations (HTTP {resp.status_code}).")
            batch = resp.json()
            if not isinstance(batch, list) or not batch:
                break
            installations.extend(item for item in batch if isinstance(item, dict))
            if len(batch) < 100:
                break
            page += 1
        return installations

    def resolve_installation_id(self, owner: str | None = None, repo: str | None = None) -> int:
        """Resolve installation ID from config, repository lookup, or single app installation."""
        if self._default_installation_id is not None:
            return self._default_installation_id

        if owner and repo:
            resp = self._http.get(
                f"/repos/{owner}/{repo}/installation",
                headers=self._app_headers(),
            )
            if resp.status_code == 200:
                data = resp.json()
                if isinstance(data, dict) and "id" in data:
                    return int(data["id"])

        installations = self.list_installations()
        if len(installations) == 1:
            return int(installations[0]["id"])
        if len(installations) == 0:
            raise GitHubAuthError(
                "GitHub App has no installations. Install the App on at least one repository."
            )
        raise GitHubAuthError(
            "Multiple GitHub App installations found; set GITHUB_INSTALLATION_ID to select one."
        )

    def get_installation_token(
        self,
        installation_id: int | None = None,
        *,
        owner: str | None = None,
        repo: str | None = None,
        force_refresh: bool = False,
    ) -> str:
        """Obtain or reuse a cached installation access token with automatic refresh."""
        inst_id = (
            installation_id
            if installation_id is not None
            else self.resolve_installation_id(owner=owner, repo=repo)
        )
        now = time.time()
        cached = self._token_cache.get(inst_id)
        if not force_refresh and cached is not None and cached.expires_at_epoch - now > 120.0:
            return cached.token

        resp = self._http.post(
            f"/app/installations/{inst_id}/access_tokens",
            headers=self._app_headers(),
        )
        if resp.status_code != 201:
            raise GitHubAuthError(
                f"Failed to mint installation access token for installation {inst_id} "
                f"(HTTP {resp.status_code})."
            )
        data = resp.json()
        if not isinstance(data, dict) or not data.get("token"):
            raise GitHubAuthError("GitHub API returned malformed installation access token.")

        expires_raw = str(data.get("expires_at", ""))
        try:
            expires_dt = datetime.fromisoformat(expires_raw.replace("Z", "+00:00"))
            expires_epoch = expires_dt.timestamp()
        except ValueError:
            expires_epoch = now + 3300.0

        permissions_raw = data.get("permissions")
        permissions = (
            {str(k): str(v) for k, v in permissions_raw.items()} if isinstance(permissions_raw, dict) else {}
        )
        token = str(data["token"])
        self._token_cache[inst_id] = _CachedInstallationToken(
            token=token,
            expires_at_epoch=expires_epoch,
            permissions=permissions,
        )
        return token

    def get_cached_permissions(self, installation_id: int) -> dict[str, str]:
        """Return permissions observed on the cached token for an installation."""
        cached = self._token_cache.get(installation_id)
        return dict(cached.permissions) if cached else {}
