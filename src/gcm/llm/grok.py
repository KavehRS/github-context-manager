"""xAI Grok client using the Responses API with strict JSON-schema structured output."""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import requests

from gcm import __version__
from gcm.errors import GrokAPIError, InvalidModelOutputError
from gcm.llm.usage import TokenUsage

log = logging.getLogger("gcm.grok")


@dataclass
class GrokResult:
    data: dict[str, Any]
    usage: TokenUsage
    model: str
    response_id: str | None


class GrokClient:
    def __init__(self, api_key: str, *, base_url: str = "https://api.x.ai/v1", model: str = "grok-4.7",
                 timeout: int = 240, max_retries: int = 3, session: requests.Session | None = None,
                 sleep: Callable[[float], None] = time.sleep):
        if not api_key:
            raise GrokAPIError("XAI_API_KEY is not set")
        self._api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.timeout = timeout
        self.max_retries = max_retries
        self.session = session or requests.Session()
        self._sleep = sleep

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
            "User-Agent": f"github-context-manager/{__version__}",
        }

    def _post(self, path: str, body: dict) -> dict:
        url = f"{self.base_url}{path}"
        last_error = "unknown error"
        for attempt in range(self.max_retries + 1):
            try:
                response = self.session.post(url, headers=self._headers(), json=body, timeout=self.timeout)
            except requests.RequestException as exc:
                last_error = exc.__class__.__name__
                if attempt < self.max_retries:
                    self._sleep(min(2 ** (attempt + 1), 30))
                    continue
                raise GrokAPIError(f"xAI request failed: {last_error}") from exc
            if response.status_code < 400:
                return response.json()
            try:
                detail = response.json()
                last_error = str(detail.get("error") or detail.get("message") or detail)[:300]
            except ValueError:
                last_error = response.text[:300]
            if response.status_code in (408, 429, 500, 502, 503, 504) and attempt < self.max_retries:
                retry_after = response.headers.get("Retry-After", "")
                delay = int(retry_after) if retry_after.isdigit() else min(2 ** (attempt + 1), 60)
                log.warning("xAI HTTP %s; retrying in %ss", response.status_code, delay)
                self._sleep(delay)
                continue
            raise GrokAPIError(f"xAI API HTTP {response.status_code}: {last_error}", status=response.status_code)
        raise GrokAPIError(f"xAI API retries exhausted: {last_error}")

    @staticmethod
    def _output_text(data: dict) -> str:
        if isinstance(data.get("output_text"), str) and data["output_text"].strip():
            return data["output_text"]
        parts: list[str] = []
        for item in data.get("output") or []:
            if item.get("type") != "message":
                continue
            for content in item.get("content") or []:
                if content.get("type") in ("output_text", "text") and isinstance(content.get("text"), str):
                    parts.append(content["text"])
                elif content.get("type") == "refusal":
                    raise InvalidModelOutputError(f"Model refused: {content.get('refusal', '')[:200]}")
        if not parts and data.get("choices"):  # Chat Completions compatibility
            parts.append(data["choices"][0].get("message", {}).get("content") or "")
        return "".join(parts)

    def generate_json(self, *, system: str, user: str, schema: dict, schema_name: str,
                      max_output_tokens: int, temperature: float | None = None,
                      model: str | None = None) -> GrokResult:
        body: dict[str, Any] = {
            "model": model or self.model,
            "input": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "text": {"format": {"type": "json_schema", "name": schema_name, "schema": schema, "strict": True}},
            "max_output_tokens": max_output_tokens,
            # Repository content must not be retained server-side.
            "store": False,
        }
        if temperature is not None:
            body["temperature"] = temperature
        data = self._post("/responses", body)
        usage = TokenUsage.from_api(data.get("usage"))
        model_used = data.get("model") or body["model"]
        try:
            parsed = self._parse(data)
        except InvalidModelOutputError as exc:
            # Failed generations are still billed; callers record this usage.
            exc.usage = usage  # type: ignore[attr-defined]
            exc.model = model_used  # type: ignore[attr-defined]
            raise
        return GrokResult(parsed, usage, model_used, data.get("id"))

    def _parse(self, data: dict) -> dict:
        if data.get("status") == "incomplete":
            reason = (data.get("incomplete_details") or {}).get("reason", "unknown")
            raise InvalidModelOutputError(f"Model output incomplete ({reason})")
        text = self._output_text(data).strip()
        if text.startswith("```"):
            text = text.strip("`")
            text = text[text.find("{"):]
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError as exc:
            raise InvalidModelOutputError(f"Model did not return valid JSON: {exc.msg}") from exc
        if not isinstance(parsed, dict):
            raise InvalidModelOutputError("Model JSON output is not an object")
        return parsed

    def list_models(self) -> list[str]:
        response = self.session.get(f"{self.base_url}/models", headers=self._headers(), timeout=30)
        if response.status_code >= 400:
            raise GrokAPIError(f"xAI API HTTP {response.status_code} listing models", status=response.status_code)
        return sorted(m.get("id", "") for m in response.json().get("data", []))
