import pytest

from gcm.errors import SafetyViolationError
from gcm.master_prompt import upsert_block
from gcm.safety import BLOCK_BEGIN, BLOCK_END, MARKDOWN_MARKER, SafetyEngine, normalize_repo_path

GITHUB_TOKEN = "ghp_" + "a" * 36
AWS_KEY = "AKIA" + "ABCDEFGHIJKLMNOP"
PRIVATE_KEY = "-----BEGIN RSA PRIVATE KEY-----\nMIIEow\n-----END RSA PRIVATE KEY-----"


@pytest.fixture
def safety(config):
    return SafetyEngine(config)


@pytest.mark.parametrize("path", [".env", "app/.env.production", "certs/server.pem", "id_rsa", ".ssh/config",
                                  "config/credentials.json", "terraform.tfstate", "data/app.sqlite3"])
def test_sensitive_paths(safety, path):
    assert safety.is_sensitive_path(path)


@pytest.mark.parametrize("path", ["README.md", "src/env.py", "docs/environment.md", "package.json"])
def test_non_sensitive_paths(safety, path):
    assert not safety.is_sensitive_path(path)


def test_redaction_of_known_secret_formats():
    text = (
        f"token={GITHUB_TOKEN}\naws={AWS_KEY}\n{PRIVATE_KEY}\n"
        "db = postgres://admin:hunter2pass@db.local/app\n"
        'password = "s3cr3tvalue"\nxai-' + "x" * 30
    )
    redacted, findings = SafetyEngine.redact(text)
    for secret in (GITHUB_TOKEN, AWS_KEY, "MIIEow", "hunter2pass", "s3cr3tvalue", "xai-" + "x" * 30):
        assert secret not in redacted
    assert "postgres://admin:[REDACTED]@db.local" in redacted
    assert 'password = "[REDACTED]"' in redacted
    names = {f.pattern for f in findings}
    assert {"github_token", "aws_access_key_id", "private_key", "url_credentials", "assigned_secret"} <= names


def test_scan_ignores_already_redacted():
    assert SafetyEngine.scan("postgres://u:[REDACTED]@host") == []


@pytest.mark.parametrize("path", ["/etc/passwd", "../x", "a/../../b", "a\\b", "", "C:/x"])
def test_path_normalization_rejects_unsafe(path):
    with pytest.raises(SafetyViolationError):
        normalize_repo_path(path)


def test_validate_write_allows_managed_new_file(safety):
    allowed = safety.managed_file_paths()
    assert safety.validate_write(".context/MEMORY.md", MARKDOWN_MARKER + "\nhi", None, allowed_paths=allowed)


@pytest.mark.parametrize("path, rule", [
    (".github/workflows/x.yml", "forbidden_path"),
    ("src/app.py", "not_allowlisted"),
    (".context/.env", "sensitive_path"),
])
def test_validate_write_rejects_paths(safety, path, rule):
    with pytest.raises(SafetyViolationError) as exc:
        safety.validate_write(path, "x", None, allowed_paths={".context/MEMORY.md", ".github/workflows/x.yml",
                                                              ".context/.env"})
    assert exc.value.rule == rule


def test_validate_write_refuses_unowned_overwrite(safety):
    allowed = safety.managed_file_paths()
    with pytest.raises(SafetyViolationError) as exc:
        safety.validate_write(".context/MEMORY.md", MARKDOWN_MARKER, "# my notes", allowed_paths=allowed)
    assert exc.value.rule == "not_owned"
    safety.validate_write(".context/MEMORY.md", MARKDOWN_MARKER + "\nnew", MARKDOWN_MARKER + "\nold",
                          allowed_paths=allowed)
    safety.validate_write(".context/context.json", '{"managed_by": "github-context-manager"}',
                          '{"managed_by": "github-context-manager", "x": 1}', allowed_paths=allowed)


def test_validate_write_blocks_secrets_and_size(safety, make_config):
    allowed = safety.managed_file_paths()
    with pytest.raises(SafetyViolationError) as exc:
        safety.validate_write(".context/MEMORY.md", f"{MARKDOWN_MARKER}\n{GITHUB_TOKEN}", None, allowed_paths=allowed)
    assert exc.value.rule == "secret_in_output"
    small = SafetyEngine(make_config(safety={"max_generated_bytes": 10}))
    with pytest.raises(SafetyViolationError) as exc:
        small.validate_write(".context/MEMORY.md", MARKDOWN_MARKER * 3, None, allowed_paths=allowed)
    assert exc.value.rule == "too_large"


def test_block_edits_must_stay_inside_markers(safety):
    block = f"{BLOCK_BEGIN}\nnew\n{BLOCK_END}"
    existing = "# Agents\n\nUser content.\n"
    updated = upsert_block(existing, block)
    assert updated.startswith(existing.rstrip())
    safety.validate_write("AGENTS.md", updated, existing, allowed_paths=set(), block_paths={"AGENTS.md"})
    replaced = upsert_block(updated, f"{BLOCK_BEGIN}\nnewer\n{BLOCK_END}")
    assert "newer" in replaced and "\nnew\n" not in replaced and "User content." in replaced
    with pytest.raises(SafetyViolationError) as exc:
        safety.validate_write("AGENTS.md", updated.replace("User content.", "Changed."), existing,
                              allowed_paths=set(), block_paths={"AGENTS.md"})
    assert exc.value.rule == "block_scope"


def test_commit_file_limit(safety):
    with pytest.raises(SafetyViolationError):
        safety.validate_commit({f".context/{i}.md": "" for i in range(10)})
