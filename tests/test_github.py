import json
import os
import stat

import jwt
import pytest
import responses

from gcm.errors import ConflictError, CredentialsError, GitHubAPIError, NotFoundError
from gcm.github.app_auth import TOKEN_PERMISSIONS, GitHubAppAuth
from gcm.github.client import GitHubClient
from gcm.github.committer import Committer
from gcm.github.manifest import build_manifest, convert_code, creation_url, save_credentials

from fakes import API, FakeRepo


def test_app_jwt_is_valid_rs256(rsa_key):
    pem, public = rsa_key
    token = GitHubAppAuth("123", pem).jwt()
    claims = jwt.decode(token, public, algorithms=["RS256"])
    assert claims["iss"] == "123"
    assert claims["exp"] - claims["iat"] <= 600


def test_invalid_private_key_rejected():
    with pytest.raises(CredentialsError):
        GitHubAppAuth("1", "not a key")
    with pytest.raises(CredentialsError):
        GitHubAppAuth("1", "-----BEGIN RSA PRIVATE KEY-----\ngarbage\n-----END RSA PRIVATE KEY-----").jwt()


def test_installation_token_is_least_privilege_and_cached(rsa_key, github):
    auth = GitHubAppAuth("123", rsa_key[0])
    assert auth.installation_token(1) == auth.installation_token(1)
    assert github.token_requests == [{"permissions": TOKEN_PERMISSIONS}]
    assert TOKEN_PERMISSIONS == {"contents": "write", "metadata": "read"}


def test_client_pagination_and_errors(rsps):
    def items(request):
        if "page=2" in request.url:
            return 200, {}, json.dumps([3])
        return 200, {"Link": f'<{API}/items?page=2>; rel="next"'}, json.dumps([1, 2])

    rsps.add_callback(responses.GET, f"{API}/items", callback=items)
    rsps.add(responses.GET, f"{API}/missing", status=404, json={"message": "Not Found"})
    rsps.add(responses.GET, f"{API}/flaky", status=502)
    rsps.add(responses.GET, f"{API}/flaky", json={"ok": True})
    rsps.add(responses.GET, f"{API}/forbidden", status=403, json={"message": "Resource not accessible"})
    client = GitHubClient(lambda: "tok", sleep=lambda s: None)
    assert list(client.paginate("/items")) == [1, 2, 3]
    assert list(client.paginate("/items", limit=1)) == [1]
    with pytest.raises(NotFoundError):
        client.get("/missing")
    assert client.get("/flaky") == {"ok": True}
    with pytest.raises(GitHubAPIError) as exc:
        client.get("/forbidden")
    assert exc.value.status == 403
    assert rsps.calls[0].request.headers["X-GitHub-Api-Version"] == "2022-11-28"


def test_secondary_rate_limit_retry(rsps):
    rsps.add(responses.GET, f"{API}/x", status=403, json={"message": "You have exceeded a secondary rate limit"},
             headers={"Retry-After": "3"})
    rsps.add(responses.GET, f"{API}/x", json={"ok": 1})
    waits = []
    assert GitHubClient(lambda: "t", sleep=waits.append).get("/x") == {"ok": 1}
    assert waits == [3]


def test_committer_atomic_commit_and_conflict_retry(github):
    repo = github.add(FakeRepo("KavehRS", "demo"))
    repo.commit({"README.md": "# demo"})
    client = GitHubClient(lambda: "tok")
    committer = Committer(client)
    head, tree = committer.head("KavehRS", "demo", "main")
    repo.commit({"other.txt": "moved"})  # branch moves after head() was read
    result = committer.commit_with_retry("KavehRS", "demo", "main", {".context/a.md": "A", ".context/b.md": "B"},
                                         "msg", base_commit=head, base_tree=tree)
    files = repo.files()
    assert files[".context/a.md"] == "A" and files["other.txt"] == "moved" and files["README.md"] == "# demo"
    assert result.files == [".context/a.md", ".context/b.md"]


def test_committer_reports_protected_branch(github):
    repo = github.add(FakeRepo("KavehRS", "locked", protected=True))
    repo.commit({"README.md": "x"})
    committer = Committer(GitHubClient(lambda: "tok"))
    head, tree = committer.head("KavehRS", "locked", "main")
    with pytest.raises(GitHubAPIError) as exc:
        committer.commit_files("KavehRS", "locked", "main", {"a": "b"}, "m", base_commit=head, base_tree=tree)
    assert not isinstance(exc.value, ConflictError)


def test_manifest_has_minimum_permissions_and_no_webhook():
    manifest = build_manifest("gcm", "https://example.com", redirect_url="http://127.0.0.1:8765/callback")
    assert manifest["default_permissions"] == {"contents": "write", "metadata": "read"}
    assert manifest["default_events"] == []
    assert manifest["hook_attributes"]["active"] is False
    assert manifest["public"] is False
    with pytest.raises(ValueError):
        build_manifest("x" * 35, "https://example.com")
    assert creation_url("my-org", "s").startswith("https://github.com/organizations/my-org/settings/apps/new")


def test_static_manifest_matches_generator():
    from conftest import ROOT

    static = json.loads((ROOT / "github-app" / "manifest.json").read_text())
    assert static == build_manifest(static["name"], static["url"])


def test_manifest_conversion_and_private_storage(rsps, tmp_path):
    rsps.add(responses.POST, f"{API}/app-manifests/abc/conversions", status=201,
             json={"id": 9, "slug": "gcm", "pem": "PEM-DATA", "client_secret": "cs", "webhook_secret": None})
    data = convert_code("abc")
    key_path, meta_path = save_credentials(data, tmp_path / "secrets")
    assert key_path.read_text() == "PEM-DATA"
    assert "pem" not in json.loads(meta_path.read_text())
    assert stat.S_IMODE(os.stat(key_path).st_mode) == 0o600
    assert stat.S_IMODE(os.stat(tmp_path / "secrets").st_mode) == 0o700
