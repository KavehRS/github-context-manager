from __future__ import annotations

import sys
from pathlib import Path

import pytest
import responses
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))

from gcm.config import Settings, config_from_dict  # noqa: E402

from fakes import FakeGitHub, FakeGrok  # noqa: E402


@pytest.fixture(scope="session")
def rsa_key() -> tuple[str, rsa.RSAPublicKey]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL, serialization.NoEncryption()
    ).decode()
    return pem, key.public_key()


@pytest.fixture
def make_config(tmp_path):
    def _make(**overrides):
        data = {
            "portfolio": {"repository": "KavehRS/github-context-manager"},
            "audit": {"directory": str(tmp_path / "audit")},
        }
        for key, value in overrides.items():
            if isinstance(value, dict) and isinstance(data.get(key), dict):
                data[key] = {**data[key], **value}
            else:
                data[key] = value
        return config_from_dict(data, base_dir=ROOT)

    return _make


@pytest.fixture
def config(make_config):
    return make_config()


@pytest.fixture
def settings(rsa_key):
    return Settings(app_id="123", private_key=rsa_key[0], xai_api_key="xai-" + "k" * 40)


@pytest.fixture
def rsps():
    with responses.RequestsMock(assert_all_requests_are_fired=False) as mock:
        yield mock


@pytest.fixture
def github(rsps):
    return FakeGitHub(rsps)


@pytest.fixture
def grok(rsps):
    return FakeGrok(rsps)


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch):
    monkeypatch.setattr("time.sleep", lambda s: None)
