"""Minimal GitHub REST client with retries, rate-limit handling, and pagination."""

from __future__ import annotations

import base64
import logging
import time
from collections.abc import Callable, Iterator
from typing import Any

import requests

from gcm import __version__
from gcm.errors import ConflictError, GitHubAPIError, NotFoundError

log = logging.getLogger("gcm.github")

API_VERSION = "2022-11-28"
USER_AGENT = f"github-context-manager/{__version__}"


class GitHubClient:
    def __init__(
        self,
        token_provider: Callable[[], str],
        *,
        api_url: str = "https://api.github.com",
        session: requests.Session | None = None,
        max_retries: int = 4,
        timeout: int = 30,
        sleep: Callable[[float], None] = time.sleep,
        auth_scheme: str = "token",
    ):
        self._token_provider = token_provider
        self.api_url = api_url.rstrip("/")
        self.session = session or requests.Session()
        self.max_retries = max_retries
        self.timeout = timeout
        self._sleep = sleep
        self._auth_scheme = auth_scheme

    def _headers(self) -> dict[str, str]:
        return {
            "Accept": "application/vnd.github+json",
            "Authorization": f"{self._auth_scheme} {self._token_provider()}",
            "X-GitHub-Api-Version": API_VERSION,
            "User-Agent": USER_AGENT,
        }

    def _retry_delay(self, response: requests.Response | None, attempt: int) -> float | None:
        if response is None:
            return min(2 ** attempt, 30)
        status = response.status_code
        if status in (500, 502, 503, 504):
            return min(2 ** attempt, 30)
        if status in (403, 429):
            retry_after = response.headers.get("Retry-After")
            if retry_after and retry_after.isdigit():
                return min(int(retry_after), 120)
            if response.headers.get("X-RateLimit-Remaining") == "0":
                reset = response.headers.get("X-RateLimit-Reset")
                if reset and reset.isdigit():
                    wait = int(reset) - int(time.time()) + 1
                    # Do not stall a CI job for long; give up if the primary limit resets far in the future.
                    return wait if 0 < wait <= 300 else None
            text = response.text.lower()
            if "secondary rate limit" in text or "abuse" in text:
                return min(60 * (attempt + 1), 180)
        return None

    def request(self, method: str, path: str, *, params: dict | None = None, json: Any = None,
                allow_404: bool = False) -> requests.Response:
        url = path if path.startswith("http") else f"{self.api_url}{path}"
        for attempt in range(self.max_retries + 1):
            response: requests.Response | None = None
            try:
                response = self.session.request(
                    method, url, headers=self._headers(), params=params, json=json, timeout=self.timeout
                )
            except requests.RequestException as exc:
                if attempt >= self.max_retries:
                    raise GitHubAPIError(f"{method} {path} failed: {exc.__class__.__name__}", path=path) from exc
                self._sleep(self._retry_delay(None, attempt) or 1)
                continue

            if response.status_code < 400:
                return response
            if response.status_code == 404 and allow_404:
                return response
            delay = self._retry_delay(response, attempt)
            if delay is not None and attempt < self.max_retries:
                log.warning("GitHub %s %s -> %s; retrying in %.0fs", method, path, response.status_code, delay)
                self._sleep(delay)
                continue
            self._raise(method, path, response)
        raise GitHubAPIError(f"{method} {path} exhausted retries", path=path)

    @staticmethod
    def _raise(method: str, path: str, response: requests.Response) -> None:
        try:
            message = response.json().get("message", "")
        except ValueError:
            message = response.text[:200]
        text = f"{method} {path} -> HTTP {response.status_code}: {message}"
        if response.status_code == 404:
            raise NotFoundError(text, status=404, path=path)
        if response.status_code == 409 or (
            response.status_code == 422 and "fast forward" in message.lower()
        ):
            raise ConflictError(text, status=response.status_code, path=path)
        raise GitHubAPIError(text, status=response.status_code, path=path)

    def get(self, path: str, **kwargs) -> Any:
        return self.request("GET", path, **kwargs).json()

    def post(self, path: str, json: Any) -> Any:
        return self.request("POST", path, json=json).json()

    def patch(self, path: str, json: Any) -> Any:
        return self.request("PATCH", path, json=json).json()

    def paginate(self, path: str, *, params: dict | None = None, item_key: str | None = None,
                 limit: int | None = None) -> Iterator[Any]:
        params = {"per_page": 100, **(params or {})}
        url: str | None = path
        count = 0
        while url:
            response = self.request("GET", url, params=params)
            data = response.json()
            items = data.get(item_key, []) if item_key else data
            for item in items:
                yield item
                count += 1
                if limit is not None and count >= limit:
                    return
            url = response.links.get("next", {}).get("url")
            params = None

    # ----- convenience wrappers ----------------------------------------------------------------

    def get_file(self, owner: str, repo: str, path: str, ref: str | None = None) -> tuple[str, str] | None:
        """Return (text, blob_sha) for a file, or None if it does not exist."""
        response = self.request(
            "GET", f"/repos/{owner}/{repo}/contents/{path}", params={"ref": ref} if ref else None, allow_404=True
        )
        if response.status_code == 404:
            return None
        data = response.json()
        if isinstance(data, list) or data.get("type") != "file":
            return None
        if data.get("encoding") == "base64" and data.get("content") is not None:
            return base64.b64decode(data["content"]).decode("utf-8", errors="replace"), data["sha"]
        return self.get_blob_text(owner, repo, data["sha"]), data["sha"]

    def get_blob_text(self, owner: str, repo: str, sha: str) -> str:
        data = self.get(f"/repos/{owner}/{repo}/git/blobs/{sha}")
        raw = base64.b64decode(data.get("content", "")) if data.get("encoding") == "base64" else data.get(
            "content", ""
        ).encode()
        return raw.decode("utf-8", errors="replace")

    def get_blob_bytes(self, owner: str, repo: str, sha: str) -> bytes:
        data = self.get(f"/repos/{owner}/{repo}/git/blobs/{sha}")
        if data.get("encoding") == "base64":
            return base64.b64decode(data.get("content", ""))
        return data.get("content", "").encode()
