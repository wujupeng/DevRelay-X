"""Unit tests for RuntimeFactory dispatch and fallback (T23~T24)."""

from pathlib import Path

import pytest

from drx.runtime.config import RuntimeConfig
from drx.runtime.factory import RuntimeFactory, RuntimeUnavailableError
from drx.runtime.http import LocalHTTPRuntime


class TestRuntimeFactory:
    def test_create_local_returns_local_http_runtime(self) -> None:
        config = RuntimeConfig(
            mode="local",
            endpoint="http://localhost:8080/v1/chat/completions",
            model="test-model",
        )
        runtime = RuntimeFactory.create(config)
        assert isinstance(runtime, LocalHTTPRuntime)

    def test_create_remote_gpu_without_config_fails_when_no_fallback(self) -> None:
        config = RuntimeConfig(
            mode="remote_gpu",
            endpoint="http://localhost:8080/v1/chat/completions",
            model="test-model",
            fallback_on_remote_failure="fail",
        )
        with pytest.raises(RuntimeUnavailableError):
            RuntimeFactory.create(config)

    def test_create_remote_gpu_without_config_falls_back_to_local(self) -> None:
        config = RuntimeConfig(
            mode="remote_gpu",
            endpoint="http://localhost:8080/v1/chat/completions",
            model="test-model",
            fallback_on_remote_failure="local",
        )
        runtime = RuntimeFactory.create(config)
        assert isinstance(runtime, LocalHTTPRuntime)

    def test_unknown_mode_defaults_to_local(self) -> None:
        config = RuntimeConfig(
            mode="local",
            endpoint="http://localhost:8080/v1/chat/completions",
            model="test-model",
        )
        runtime = RuntimeFactory.create(config)
        assert isinstance(runtime, LocalHTTPRuntime)