import uuid

import pytest
from pydantic import ValidationError

from windows_gpu_node.backends import RealOllamaBackend
from windows_gpu_node.models import InferenceRequest


def _request(**overrides: object) -> InferenceRequest:
    data: dict[str, object] = {
        "request_id": uuid.uuid4(),
        "model": "qwen2.5-coder:3b",
        "prompt": "x",
    }
    data.update(overrides)
    return InferenceRequest(**data)


def test_default_response_format_is_absent() -> None:
    request = _request()
    assert request.response_format is None
    body = RealOllamaBackend._body(request, stream=False)
    assert "format" not in body


def test_json_mode_is_forwarded_to_ollama_format() -> None:
    request = _request(response_format="json")
    body = RealOllamaBackend._body(request, stream=False)
    assert body["format"] == "json"


def test_schema_is_forwarded_to_ollama_format() -> None:
    schema = {"type": "object", "properties": {"x": {"type": "string"}}}
    request = _request(response_format=schema)
    body = RealOllamaBackend._body(request, stream=False)
    assert body["format"] == schema


@pytest.mark.parametrize("bad", ["yaml", 123, ["json"], {"bad": object()}])
def test_invalid_response_format_is_rejected(bad: object) -> None:
    with pytest.raises(ValidationError):
        _request(response_format=bad)


def test_oversize_schema_is_rejected() -> None:
    schema = {"type": "object", "description": "x" * 40000}
    with pytest.raises(ValidationError):
        _request(response_format=schema)


def test_unexpected_field_still_rejected() -> None:
    with pytest.raises(ValidationError):
        InferenceRequest(
            request_id=uuid.uuid4(),
            model="qwen2.5-coder:3b",
            prompt="x",
            unexpected=True,
        )