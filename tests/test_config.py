import pytest

from gcm.config import Settings, config_from_dict, load_config
from gcm.errors import ConfigError, CredentialsError

from conftest import ROOT


def test_repository_config_file_loads():
    config = load_config(ROOT / "gcm.yaml")
    assert config.grok.model == "grok-4.7"
    assert config.pricing["grok-4.7"].output == 6.0
    assert config.memory.memory_path == ".context/MEMORY.md"
    assert config.portfolio.repository == "KavehRS/github-context-manager"
    assert config.resolve(config.master_prompt.template).exists()


def test_defaults_apply_for_missing_sections():
    config = config_from_dict({"portfolio": {"enabled": False}})
    assert config.discovery.include == ["*"]
    assert config.budget.max_cost_usd_per_run == 3.0


@pytest.mark.parametrize(
    "data, message",
    [
        ({"unknown": 1}, "unknown key"),
        ({"discovery": {"include_forks": "yes"}}, "invalid value"),
        ({"budget": {"max_cost_usd_per_repo": 5, "max_cost_usd_per_run": 1}}, "cannot exceed"),
        ({"memory": {"directory": "../escape"}}, "relative path"),
        ({"portfolio": {"repository": "no-slash"}}, "owner/name"),
        ({"pricing": {"m": {"input": "x", "output": 1}}}, "invalid value"),
    ],
)
def test_invalid_config_rejected(data, message):
    with pytest.raises(ConfigError, match=message):
        config_from_dict(data)


def test_settings_from_env(monkeypatch, tmp_path):
    key_file = tmp_path / "key.pem"
    key_file.write_text("-----BEGIN RSA PRIVATE KEY-----\nabc\n-----END RSA PRIVATE KEY-----\n")
    monkeypatch.setenv("GCM_APP_ID", " 42 ")
    monkeypatch.delenv("GCM_APP_PRIVATE_KEY", raising=False)
    monkeypatch.setenv("GCM_APP_PRIVATE_KEY_PATH", str(key_file))
    monkeypatch.setenv("XAI_API_KEY", "xai-abc")
    monkeypatch.setenv("GCM_DRY_RUN", "true")
    monkeypatch.setenv("GCM_REPOSITORIES", "a/b, c/d")
    settings = Settings.from_env()
    assert settings.app_id == "42"
    assert "PRIVATE KEY" in settings.private_key
    assert settings.dry_run is True
    assert settings.repositories == ["a/b", "c/d"]
    assert "xai-abc" not in repr(settings)


def test_escaped_newlines_in_private_key(monkeypatch):
    monkeypatch.setenv("GCM_APP_PRIVATE_KEY", "-----BEGIN RSA PRIVATE KEY-----\\nabc\\n-----END RSA PRIVATE KEY-----")
    assert Settings.from_env().private_key.count("\n") == 2


def test_missing_credentials():
    with pytest.raises(CredentialsError, match="GCM_APP_ID"):
        Settings().require_github()
    with pytest.raises(CredentialsError, match="XAI_API_KEY"):
        Settings().require_grok()
    Settings(offline=True).require_grok()
