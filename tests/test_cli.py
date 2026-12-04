import json

from gcm.cli import main

from conftest import ROOT
from fakes import FakeRepo


def test_validate_config(capsys):
    assert main(["--config", str(ROOT / "gcm.yaml"), "validate-config"]) == 0
    assert "valid" in capsys.readouterr().out


def test_app_manifest_output(capsys):
    assert main(["app-manifest", "--name", "my-gcm"]) == 0
    manifest = json.loads(capsys.readouterr().out)
    assert manifest["name"] == "my-gcm"
    assert manifest["default_permissions"] == {"contents": "write", "metadata": "read"}


def test_run_without_credentials_exits_2(monkeypatch, capsys):
    for name in ("GCM_APP_ID", "GCM_APP_PRIVATE_KEY", "GCM_APP_PRIVATE_KEY_PATH", "XAI_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    assert main(["--config", str(ROOT / "gcm.yaml"), "run", "--dry-run"]) == 2
    assert "Missing GitHub App credentials" in capsys.readouterr().err


def test_check_and_dry_run_end_to_end(monkeypatch, capsys, rsa_key, github, grok, tmp_path):
    github.add(FakeRepo("KavehRS", "github-context-manager")).commit({"README.md": "# gcm"})
    config = tmp_path / "gcm.yaml"
    config.write_text(
        (ROOT / "gcm.yaml").read_text()
        .replace("prompts/", f"{ROOT}/prompts/").replace("templates/", f"{ROOT}/templates/")
        .replace("directory: audit-logs", f"directory: {tmp_path}/audit")
    )
    monkeypatch.setenv("GCM_APP_ID", "123")
    monkeypatch.setenv("GCM_APP_PRIVATE_KEY", rsa_key[0])
    monkeypatch.setenv("XAI_API_KEY", "xai-" + "k" * 40)
    assert main(["--config", str(config), "check"]) == 0
    out = capsys.readouterr().out
    assert "[ok] GitHub App 'gcm-test'" in out and "model 'grok-4.7' available" in out
    assert "xai-kkkk" not in out

    assert main(["--config", str(config), "run", "--dry-run", "--output-dir", str(tmp_path / "out")]) == 0
    out = capsys.readouterr().out
    assert "dry_run" in out and github.writes == []
