"""GitHub App manifest generation and the local manifest-flow helper (`gcm create-app`).

The manifest flow needs the account owner's browser session, so it runs on the owner's machine:
a loopback HTTP server posts the manifest to GitHub, receives the temporary code on the redirect,
exchanges it for the App credentials, and stores them in a private local directory.
"""

from __future__ import annotations

import html
import json
import os
import secrets
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import requests

from gcm.github.client import API_VERSION, USER_AGENT

DEFAULT_PERMISSIONS = {"contents": "write", "metadata": "read"}


def build_manifest(name: str, homepage: str, redirect_url: str | None = None,
                   description: str | None = None) -> dict:
    if len(name) > 34:
        raise ValueError("GitHub App names are limited to 34 characters")
    manifest: dict = {
        "name": name,
        "url": homepage,
        "description": description
        or "Maintains AI-ready repository memory (.context/) and synchronizes the Master Prompt.",
        "public": False,
        "default_permissions": dict(DEFAULT_PERMISSIONS),
        "default_events": [],
        # No webhook: the manager runs on a schedule from GitHub Actions.
        "hook_attributes": {"url": homepage, "active": False},
    }
    if redirect_url:
        manifest["redirect_url"] = redirect_url
    return manifest


def creation_url(org: str | None, state: str) -> str:
    base = f"https://github.com/organizations/{org}/settings/apps/new" if org else "https://github.com/settings/apps/new"
    return f"{base}?state={state}"


def convert_code(code: str, api_url: str = "https://api.github.com") -> dict:
    response = requests.post(
        f"{api_url}/app-manifests/{code}/conversions",
        headers={"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": API_VERSION,
                 "User-Agent": USER_AGENT},
        timeout=30,
    )
    response.raise_for_status()
    return response.json()


def save_credentials(data: dict, directory: Path) -> tuple[Path, Path]:
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(directory, 0o700)
    slug = data["slug"]
    key_path = directory / f"{slug}.private-key.pem"
    meta_path = directory / f"{slug}.json"
    for path, content in (
        (key_path, data["pem"]),
        (meta_path, json.dumps({k: v for k, v in data.items() if k != "pem"}, indent=2)),
    ):
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
    return key_path, meta_path


def run_manifest_flow(name: str, homepage: str, *, org: str | None = None, port: int = 8765,
                      output_dir: Path = Path(".secrets"), open_browser: bool = True) -> dict:
    state = secrets.token_urlsafe(24)
    redirect = f"http://127.0.0.1:{port}/callback"
    manifest = build_manifest(name, homepage, redirect_url=redirect)
    target = creation_url(org, state)
    result: dict = {}
    done = threading.Event()

    form = f"""<!doctype html><html><head><meta charset="utf-8"><title>Create GitHub App</title></head>
<body style="font-family:system-ui;max-width:40rem;margin:4rem auto">
<h1>Create the GitHub Context Manager App</h1>
<p>Permissions requested: <b>Metadata: read</b>, <b>Contents: read &amp; write</b>. No webhook.</p>
<form id="f" action="{html.escape(target)}" method="post">
<input type="hidden" name="manifest" value="{html.escape(json.dumps(manifest))}">
<button type="submit">Continue to GitHub</button></form></body></html>"""

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):  # silence default stderr logging
            pass

        def _send(self, status: int, body: str) -> None:
            payload = body.encode()
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def do_GET(self):  # noqa: N802
            parsed = urlparse(self.path)
            if parsed.path == "/":
                self._send(200, form)
                return
            if parsed.path != "/callback":
                self._send(404, "Not found")
                return
            query = parse_qs(parsed.query)
            if query.get("state", [""])[0] != state or "code" not in query:
                self._send(400, "Invalid state or missing code.")
                return
            try:
                data = convert_code(query["code"][0])
                key_path, meta_path = save_credentials(data, output_dir)
                result.update(app_id=data["id"], slug=data["slug"], html_url=data.get("html_url"),
                              client_id=data.get("client_id"), key_path=str(key_path), meta_path=str(meta_path))
                self._send(200, "<h1>GitHub App created.</h1><p>You can close this tab and return to the terminal.</p>")
            except Exception as exc:  # noqa: BLE001 - surface any failure to the browser and the CLI
                result["error"] = f"{exc.__class__.__name__}: {exc}"
                self._send(500, "Conversion failed; see the terminal.")
            finally:
                done.set()

    server = HTTPServer(("127.0.0.1", port), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    start = f"http://127.0.0.1:{port}/"
    print(f"Open {start} in your browser (signed in to GitHub as the App owner).", flush=True)
    if open_browser:
        webbrowser.open(start)
    try:
        done.wait()
    finally:
        server.shutdown()
    return result
