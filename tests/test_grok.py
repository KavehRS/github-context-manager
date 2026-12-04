import json

import pytest
import responses

from gcm.errors import GrokAPIError, InvalidModelOutputError
from gcm.llm.grok import GrokClient
from gcm.memory import MEMORY_SCHEMA

from fakes import XAI, FakeGrok, memory_payload


def _client():
    return GrokClient("xai-" + "k" * 40, sleep=lambda s: None)


def test_generate_json_request_and_parsing(rsps):
    fake = FakeGrok(rsps)
    result = _client().generate_json(system="sys", user="usr", schema=MEMORY_SCHEMA, schema_name="repository_memory",
                                     max_output_tokens=1000)
    assert result.data["category"] == "static-website"
    assert result.usage.input_tokens == 10_000 and result.usage.cached_input_tokens == 2_000
    body = fake.requests[0]
    assert body["store"] is False
    assert body["text"]["format"]["type"] == "json_schema" and body["text"]["format"]["strict"] is True
    assert body["input"][0] == {"role": "system", "content": "sys"}
    assert "temperature" not in body
    auth = rsps.calls[0].request.headers["Authorization"]
    assert auth.startswith("Bearer xai-")


def test_retries_transient_errors(rsps):
    fake = FakeGrok(rsps)
    fake.queue = [(503, {"error": "busy"}), (429, {"error": "slow down"})]
    result = _client().generate_json(system="s", user="u", schema={}, schema_name="x", max_output_tokens=10)
    assert result.data["summary"] and len(fake.requests) == 3


def test_auth_error_not_retried(rsps):
    fake = FakeGrok(rsps)
    fake.queue = [(401, {"error": "Incorrect API key"})]
    with pytest.raises(GrokAPIError) as exc:
        _client().generate_json(system="s", user="u", schema={}, schema_name="x", max_output_tokens=10)
    assert exc.value.status == 401 and len(fake.requests) == 1
    assert "xai-kkkk" not in str(exc.value)


def test_invalid_json_carries_usage(rsps):
    fake = FakeGrok(rsps)
    fake.queue = [(200, FakeGrok.response({}, text="not json"))]
    with pytest.raises(InvalidModelOutputError) as exc:
        _client().generate_json(system="s", user="u", schema={}, schema_name="x", max_output_tokens=10)
    assert exc.value.usage.output_tokens == 1500


def test_incomplete_and_fenced_outputs(rsps):
    fake = FakeGrok(rsps)
    incomplete = FakeGrok.response({})
    incomplete.update(status="incomplete", incomplete_details={"reason": "max_output_tokens"})
    fake.queue = [(200, incomplete),
                  (200, FakeGrok.response({}, text="```json\n" + json.dumps(memory_payload()) + "\n```"))]
    with pytest.raises(InvalidModelOutputError, match="max_output_tokens"):
        _client().generate_json(system="s", user="u", schema={}, schema_name="x", max_output_tokens=10)
    result = _client().generate_json(system="s", user="u", schema={}, schema_name="x", max_output_tokens=10)
    assert result.data["category"] == "static-website"


def test_list_models(rsps):
    FakeGrok(rsps)
    assert _client().list_models() == ["grok-4.7"]
    rsps.replace(responses.GET, f"{XAI}/models", status=401, json={})
    with pytest.raises(GrokAPIError):
        _client().list_models()
