import secrets
from pathlib import Path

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
            endpoint=(
                "http://user:"
                + secrets.token_urlsafe(32)
                + "@127.0.0.1:8080/generate"
            ),
            model="configured",
        )
    with pytest.raises(ValidationError, match="credentials"):
        RuntimeConfig(
            endpoint=(
                "http://127.0.0.1:8080/generate?token="
                + secrets.token_urlsafe(32)
            ),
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


def test_remote_gpu_runtime_type_validates_https_ca_and_token_env(
    tmp_path: Path,
) -> None:
    ca_bundle = tmp_path / "trusted-ca.pem"
    ca_bundle.write_text("test-only CA placeholder", encoding="utf-8")
    config = RuntimeConfig(
        type="remote_gpu",
        endpoint="https://192.168.2.2:8765",
        model="qwen2.5-coder:3b",
        ca_bundle_file=ca_bundle,
        token_env_var="DRX_REMOTE_GPU_TOKEN",
    )
    assert config.type == "remote_gpu"
    assert config.timeout_seconds == 120


def test_remote_gpu_runtime_type_rejects_invalid_transport_and_token_env(
    tmp_path: Path,
) -> None:
    ca_bundle = tmp_path / "trusted-ca.pem"
    ca_bundle.write_text("test-only CA placeholder", encoding="utf-8")
    with pytest.raises(ValidationError, match="base HTTPS URL"):
        RuntimeConfig(
            type="remote_gpu",
            endpoint="http://192.168.2.2:8765",
            model="qwen2.5-coder:3b",
            ca_bundle_file=ca_bundle,
        )
    with pytest.raises(ValidationError, match="uppercase environment variable"):
        RuntimeConfig(
            type="remote_gpu",
            endpoint="https://192.168.2.2:8765",
            model="qwen2.5-coder:3b",
            ca_bundle_file=ca_bundle,
            token_env_var="bad-token",
        )


def test_remote_gpu_runtime_type_rejects_tokens_over_node_limit(
    tmp_path: Path,
) -> None:
    ca_bundle = tmp_path / "trusted-ca.pem"
    ca_bundle.write_text("test-only CA placeholder", encoding="utf-8")
    with pytest.raises(ValidationError, match="Node API limit of 8192"):
        RuntimeConfig(
            type="remote_gpu",
            endpoint="https://192.168.2.2:8765",
            model="qwen2.5-coder:3b",
            ca_bundle_file=ca_bundle,
            max_tokens=8193,
        )
