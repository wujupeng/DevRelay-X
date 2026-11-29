import pytest
from pydantic import ValidationError

from drx.runtime.config import RuntimeConfig


def test_runtime_requires_loopback_endpoint_and_explicit_model() -> None:
    with pytest.raises(ValidationError, match="loopback"):
        RuntimeConfig(endpoint="https://example.com/v1/chat/completions", model="configured")
    with pytest.raises(ValidationError, match="must be configured"):
        RuntimeConfig(endpoint="http://127.0.0.1:8080/v1/chat/completions", model=" ")


def test_runtime_rejects_credentials_embedded_in_endpoint() -> None:
    with pytest.raises(ValidationError, match="credentials"):
        RuntimeConfig(
            endpoint="http://user:password@127.0.0.1:8080/generate",
            model="configured",
        )
    with pytest.raises(ValidationError, match="credentials"):
        RuntimeConfig(
            endpoint="http://127.0.0.1:8080/generate?token=secret",
            model="configured",
        )

def test_runtime_remote_gpu_allows_private_ip() -> None:
    config = RuntimeConfig(
        endpoint="http://192.168.2.2:11434/v1/chat/completions",
        model="qwen2.5-coder:3b",
        mode="remote_gpu",
    )
    assert config.mode == "remote_gpu"


def test_runtime_remote_gpu_rejects_public_ip() -> None:
    with pytest.raises(ValidationError, match="private"):
        RuntimeConfig(
            endpoint="http://8.8.8.8:11434/v1/chat/completions",
            model="test",
            mode="remote_gpu",
        )


def test_runtime_remote_gpu_rejects_hostname() -> None:
    with pytest.raises(ValidationError, match="IP address"):
        RuntimeConfig(
            endpoint="http://example.com:11434/v1/chat/completions",
            model="test",
            mode="remote_gpu",
        )
