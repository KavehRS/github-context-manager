"""In-memory fake of the GitHub REST + Git Data APIs and the xAI Responses API, built on `responses`."""

from __future__ import annotations

import base64
import hashlib
import json
import re
from dataclasses import dataclass, field
from urllib.parse import parse_qs, urlparse

import responses

API = "https://api.github.com"
XAI = "https://api.x.ai/v1"


def _sha(data: bytes) -> str:
    return hashlib.sha1(data, usedforsecurity=False).hexdigest()


@dataclass
class FakeRepo:
    owner: str
    name: str
    installation_id: int = 1
    private: bool = False
    archived: bool = False
    fork: bool = False
    default_branch: str = "main"
    description: str | None = None
    pushed_at: str = "2026-11-20T10:00:00Z"
    languages: dict = field(default_factory=dict)
    protected: bool = False
    blobs: dict[str, bytes] = field(default_factory=dict)
    trees: dict[str, dict[str, str]] = field(default_factory=dict)
    commits: dict[str, dict] = field(default_factory=dict)
    ref: str | None = None

    @property
    def full_name(self) -> str:
        return f"{self.owner}/{self.name}"

    def put_blob(self, data: bytes) -> str:
        sha = _sha(b"blob" + data)
        self.blobs[sha] = data
        return sha

    def put_tree(self, mapping: dict[str, str]) -> str:
        sha = _sha(json.dumps(sorted(mapping.items())).encode())
        self.trees[sha] = dict(mapping)
        return sha

    def commit(self, files: dict[str, str | bytes], message: str = "commit", author: str = "dev",
               delete: list[str] | None = None) -> str:
        base = dict(self.trees[self.commits[self.ref]["tree"]]) if self.ref else {}
        for path, content in files.items():
            data = content.encode() if isinstance(content, str) else content
            base[path] = self.put_blob(data)
        for path in delete or []:
            base.pop(path, None)
        tree = self.put_tree(base)
        sha = _sha(f"{tree}{self.ref}{message}{len(self.commits)}".encode())
        self.commits[sha] = {"tree": tree, "parents": [self.ref] if self.ref else [], "message": message,
                             "author": author, "date": "2026-11-20T10:00:00Z"}
        self.ref = sha
        return sha

    def files(self) -> dict[str, str]:
        if not self.ref:
            return {}
        tree = self.trees[self.commits[self.ref]["tree"]]
        return {p: self.blobs[s].decode("utf-8", errors="replace") for p, s in tree.items()}

    def api(self) -> dict:
        size = sum(len(b) for b in self.blobs.values()) // 1024 + (1 if self.ref else 0)
        return {
            "name": self.name, "full_name": self.full_name, "owner": {"login": self.owner},
            "private": self.private, "archived": self.archived, "fork": self.fork, "disabled": False,
            "default_branch": self.default_branch, "description": self.description,
            "html_url": f"https://github.com/{self.full_name}", "pushed_at": self.pushed_at,
            "size": size, "topics": [], "language": next(iter(self.languages), None), "license": None,
        }


class FakeGitHub:
    def __init__(self, rsps: responses.RequestsMock):
        self.rsps = rsps
        self.repos: dict[str, FakeRepo] = {}
        self.installations = [{"id": 1, "account": {"login": "KavehRS"}, "suspended_at": None}]
        self.token_requests: list[dict] = []
        self.writes: list[tuple[str, str]] = []
        self._register()

    def add(self, repo: FakeRepo) -> FakeRepo:
        self.repos[repo.full_name.lower()] = repo
        return repo

    def _repo(self, owner: str, name: str) -> FakeRepo | None:
        return self.repos.get(f"{owner}/{name}".lower())

    @staticmethod
    def _json(status: int, body) -> tuple[int, dict, str]:
        return status, {"Content-Type": "application/json"}, json.dumps(body)

    def _register(self) -> None:
        r = self.rsps
        r.add_callback(responses.GET, f"{API}/app", callback=lambda req: self._json(
            200, {"id": 123, "slug": "gcm-test", "permissions": {"contents": "write", "metadata": "read"}}))
        r.add_callback(responses.GET, re.compile(rf"{API}/app/installations(\?.*)?$"),
                       callback=lambda req: self._json(200, self.installations))
        r.add_callback(responses.POST, re.compile(rf"{API}/app/installations/\d+/access_tokens"),
                       callback=self._token)
        r.add_callback(responses.GET, re.compile(rf"{API}/installation/repositories.*"), callback=self._list_repos)
        r.add_callback(responses.GET, re.compile(rf"{API}/repos/[^/]+/[^/]+(/.*)?(\?.*)?$"), callback=self._get)
        r.add_callback(responses.POST, re.compile(rf"{API}/repos/[^/]+/[^/]+/git/.*"), callback=self._post)
        r.add_callback(responses.PATCH, re.compile(rf"{API}/repos/[^/]+/[^/]+/git/refs/heads/.*"),
                       callback=self._patch_ref)

    def _token(self, request):
        body = json.loads(request.body or "{}")
        self.token_requests.append(body)
        return self._json(201, {"token": "ghs_" + "t" * 36, "expires_at": "2099-01-01T00:00:00Z"})

    def _list_repos(self, request):
        repos = [r.api() for r in self.repos.values()]
        return self._json(200, {"total_count": len(repos), "repositories": repos})

    def _get(self, request):
        parsed = urlparse(request.url)
        query = parse_qs(parsed.query)
        parts = parsed.path.split("/")[2:]  # owner, name, ...
        owner, name, rest = parts[0], parts[1], parts[2:]
        repo = self._repo(owner, name)
        if repo is None:
            return self._json(404, {"message": "Not Found"})
        if not rest:
            return self._json(200, repo.api())
        if rest == ["installation"]:
            return self._json(200, {"id": repo.installation_id})
        if rest == ["languages"]:
            return self._json(200, repo.languages)
        if rest == ["commits"]:
            items, sha = [], repo.ref
            while sha and len(items) < int(query.get("per_page", ["30"])[0]):
                c = repo.commits[sha]
                items.append({"sha": sha, "author": {"login": c["author"]},
                              "commit": {"message": c["message"], "committer": {"date": c["date"]},
                                         "author": {"name": c["author"]}}})
                sha = c["parents"][0] if c["parents"] else None
            return self._json(200, items)
        if rest[:3] == ["git", "ref", "heads"]:
            if not repo.ref:
                return self._json(409, {"message": "Git Repository is empty."})
            return self._json(200, {"object": {"sha": repo.ref, "type": "commit"}})
        if rest[:2] == ["git", "commits"]:
            commit = repo.commits.get(rest[2])
            return self._json(200, {"sha": rest[2], "tree": {"sha": commit["tree"]}}) if commit else self._json(
                404, {"message": "Not Found"})
        if rest[:2] == ["git", "trees"]:
            tree = repo.trees.get(rest[2])
            if tree is None:
                return self._json(404, {"message": "Not Found"})
            entries = [{"path": p, "type": "blob", "sha": s, "size": len(repo.blobs[s]), "mode": "100644"}
                       for p, s in sorted(tree.items())]
            return self._json(200, {"sha": rest[2], "tree": entries, "truncated": False})
        if rest[:2] == ["git", "blobs"]:
            data = repo.blobs.get(rest[2])
            if data is None:
                return self._json(404, {"message": "Not Found"})
            return self._json(200, {"sha": rest[2], "encoding": "base64", "content": base64.b64encode(data).decode()})
        if rest[0] == "contents":
            path = "/".join(rest[1:])
            files = repo.files()
            if path not in files:
                return self._json(404, {"message": "Not Found"})
            data = files[path].encode()
            tree = repo.trees[repo.commits[repo.ref]["tree"]]
            return self._json(200, {"type": "file", "encoding": "base64", "sha": tree[path],
                                    "content": base64.b64encode(data).decode()})
        return self._json(404, {"message": f"unhandled {parsed.path}"})

    def _post(self, request):
        parts = urlparse(request.url).path.split("/")[2:]
        repo = self._repo(parts[0], parts[1])
        body = json.loads(request.body)
        kind = parts[3]
        if kind == "blobs":
            return self._json(201, {"sha": repo.put_blob(body["content"].encode())})
        if kind == "trees":
            base = dict(repo.trees[body["base_tree"]]) if body.get("base_tree") else {}
            for item in body["tree"]:
                base[item["path"]] = item["sha"]
            return self._json(201, {"sha": repo.put_tree(base)})
        if kind == "commits":
            sha = _sha(f"{body['tree']}{body['parents']}{body['message']}".encode())
            repo.commits[sha] = {"tree": body["tree"], "parents": body["parents"], "message": body["message"],
                                 "author": "gcm-test[bot]", "date": "2026-12-04T10:00:00Z"}
            return self._json(201, {"sha": sha, "html_url": f"https://github.com/{repo.full_name}/commit/{sha}"})
        return self._json(404, {"message": "unhandled"})

    def _patch_ref(self, request):
        parts = urlparse(request.url).path.split("/")[2:]
        repo = self._repo(parts[0], parts[1])
        body = json.loads(request.body)
        if repo.protected:
            return self._json(422, {"message": "Protected branch update failed"})
        new = repo.commits[body["sha"]]
        if not body.get("force") and repo.ref not in new["parents"]:
            return self._json(422, {"message": "Update is not a fast forward"})
        repo.ref = body["sha"]
        self.writes.append((repo.full_name, body["sha"]))
        return self._json(200, {"object": {"sha": body["sha"]}})


def memory_payload(**overrides) -> dict:
    memory = {
        "summary": "A demo static website.",
        "purpose": "Shows information about climbing courses.",
        "category": "static-website",
        "status": "active",
        "audience": "Visitors interested in climbing courses.",
        "tech_stack": {"languages": ["HTML", "CSS"], "frameworks": [], "tools": ["GitHub Pages"]},
        "architecture": "Plain HTML pages with a shared stylesheet.",
        "key_components": [{"path": "index.html", "description": "Landing page."},
                           {"path": "does/not/exist.py", "description": "Hallucinated."}],
        "entry_points": [{"path": "index.html", "description": "Site root."}],
        "setup_and_usage": ["Open index.html in a browser."],
        "configuration": [],
        "conventions": ["Keep pages in the repository root."],
        "external_integrations": [],
        "risks_and_gaps": ["No tests."],
        "open_questions": [],
        "agent_guidance": ["Edit HTML directly; there is no build step."],
    }
    memory.update(overrides)
    return memory


class FakeGrok:
    def __init__(self, rsps: responses.RequestsMock, payload: dict | None = None):
        self.requests: list[dict] = []
        self.payload = payload or memory_payload()
        self.queue: list[tuple[int, dict]] = []
        rsps.add_callback(responses.POST, f"{XAI}/responses", callback=self._respond)
        rsps.add_callback(responses.GET, f"{XAI}/models",
                          callback=lambda req: (200, {}, json.dumps({"data": [{"id": "grok-4.7"}]})))

    def _respond(self, request):
        body = json.loads(request.body)
        self.requests.append(body)
        if self.queue:
            status, data = self.queue.pop(0)
            return status, {"Content-Type": "application/json"}, json.dumps(data)
        return 200, {"Content-Type": "application/json"}, json.dumps(self.response(self.payload))

    @staticmethod
    def response(payload: dict, *, text: str | None = None) -> dict:
        output_text = text if text is not None else json.dumps(payload)
        return {
            "id": "resp_123",
            "model": "grok-4.7",
            "status": "completed",
            "output": [{"type": "reasoning", "summary": []},
                       {"type": "message", "role": "assistant",
                        "content": [{"type": "output_text", "text": output_text}]}],
            "usage": {"input_tokens": 10_000, "input_tokens_details": {"cached_tokens": 2_000},
                      "output_tokens": 1_500, "output_tokens_details": {"reasoning_tokens": 500}},
        }
