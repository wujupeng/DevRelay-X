"""Unit tests for RuntimeFactory dispatch and fallback (T23~T24)."""

from pathlib import Path
from unittest.mock import Mock, patch

import pytest

from drx.runtime.config import RuntimeConfig
from drx.runtime.factory import RuntimeFactory, RuntimeUnavailableError
from drx.runtime.http import LocalHTTPRuntime
from drx.runtime.local_ollama import LocalOllamaRuntimeAdapter


class TestRuntimeFactory:
    def test_create_local_returns_local_http_runtime(self) -> None:
        config = RuntimeConfig(
            mode="local",
            endpoint="http://localhost:8080/v1/chat/completions",
            model="test-model",
        )
        runtime = RuntimeFactory.create(config, audit_logger=Mock())
        assert isinstance(runtime, LocalHTTPRuntime)

    def test_create_local_gpu_returns_loopback_ollama_adapter(self) -> None:
        config = RuntimeConfig(
            type="local_gpu",
            node_id="workstation-gpu",
            endpoint="http://127.0.0.1:11434",
            model="qwen2.5-coder:3b",
        )
        runtime = RuntimeFactory.create(config, audit_logger=Mock())
        assert isinstance(runtime, LocalOllamaRuntimeAdapter)
        assert runtime.identify()["node_id"] == "workstation-gpu"
        runtime.shutdown()

    def test_create_remote_gpu_without_config_fails_when_no_fallback(self) -> None:
        config = RuntimeConfig(
            mode="remote_gpu",
            endpoint="http://localhost:8080/v1/chat/completions",
            model="test-model",
            fallback_on_remote_failure="fail",
        )
        with pytest.raises(RuntimeUnavailableError):
            RuntimeFactory.create(config)

    def test_create_remote_gpu_never_falls_back_to_local(self) -> None:
        config = RuntimeConfig(
            mode="remote_gpu",
            endpoint="http://localhost:8080/v1/chat/completions",
            model="test-model",
            fallback_on_remote_failure="local",
        )
        with pytest.raises(RuntimeUnavailableError):
            RuntimeFactory.create(config)

    def test_new_remote_gpu_runtime_type_creates_remote_adapter(
        self,
        tmp_path: Path,
    ) -> None:
        ca_bundle = tmp_path / "trusted-ca.pem"
        ca_bundle.write_text("test-only", encoding="utf-8")
        config = RuntimeConfig(
            type="remote_gpu",
            endpoint="https://192.168.2.2:8765",
            model="qwen2.5-coder:3b",
            ca_bundle_file=ca_bundle,
        )
        with patch("drx.runtime.factory.RemoteGpuRuntimeAdapter") as adapter_factory:
            runtime = RuntimeFactory.create(config, audit_logger=Mock())
        assert runtime is adapter_factory.return_value
        assert adapter_factory.call_args.args[0].model_id == "qwen2.5-coder:3b"
        assert adapter_factory.call_args.args[0].endpoint == "https://192.168.2.2:8765"

    def test_remote_adapter_initialization_failure_does_not_fallback(
        self,
        tmp_path: Path,
    ) -> None:
        ca_bundle = tmp_path / "trusted-ca.pem"
        ca_bundle.write_text("test-only", encoding="utf-8")
        config = RuntimeConfig(
            type="remote_gpu",
            endpoint="https://192.168.2.2:8765",
            model="qwen2.5-coder:3b",
            ca_bundle_file=ca_bundle,
            fallback_on_remote_failure="local",
        )
        with (
            patch(
                "drx.runtime.factory.RemoteGpuRuntimeAdapter",
                side_effect=ValueError("test-only initialization failure"),
            ),
            pytest.raises(RuntimeUnavailableError, match="ValueError"),
        ):
            RuntimeFactory.create(config)

    def test_unknown_mode_defaults_to_local(self) -> None:
        config = RuntimeConfig(
            mode="local",
            endpoint="http://localhost:8080/v1/chat/completions",
            model="test-model",
        )
        runtime = RuntimeFactory.create(config, audit_logger=Mock())
        assert isinstance(runtime, LocalHTTPRuntime)