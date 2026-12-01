import json
import secrets
from pathlib import Path
from unittest.mock import patch
from uuid import UUID

import httpx
import pytest

from drx.runtime.remote_gpu import (
    RemoteGpuConnectionError,
    RemoteGpuHttpError,
    RemoteGpuInferenceTimeout,
    RemoteGpuNodeConfig,
    RemoteGpuNodeError,
    RemoteGpuRuntimeAdapter,
)

_TEST_TOKEN = secrets.token_urlsafe(32)
_REAL_HTTPX_CLIENT = httpx.Client


def build_config(tmp_path: Path, **overrides: object) -> RemoteGpuNodeConfig:
    ca_bundle = tmp_path / "trusted-ca.pem"
    ca_bundle.write_text("test-only CA placeholder", encoding="utf-8")
    values: dict[str, object] = {
        "endpoint": "https://192.168.2.2:8765",
        "ca_bundle_file": ca_bundle,
        "job_timeout_seconds": 2,
        "model_id": "qwen2.5-coder:3b",
    }
    values.update(overrides)
    return RemoteGpuNodeConfig.model_validate(values)


def started(
    request_id: str,
    *,
    mock: bool,
    backend: str,
    model: str = "qwen2.5-coder:3b",
) -> str:
    payload = {
        "request_id": request_id,
        "node_id": "Node-002",
        "model": model,
        "mock": mock,
        "inference_backend": backend,
    }
    return (
        "event: started\n"
        f"data: {json.dumps(payload)}\n\n"
    )


def token(request_id: str, delta: str) -> str:
    return (
        "event: token\n"
        f'data: {json.dumps({"request_id": request_id, "delta": delta})}\n\n'
    )


def completed(
    request_id: str,
    *,
    mock: bool,
    backend: str,
    usage: dict[str, int] | None = None,
) -> str:
    payload: dict[str, object] = {
        "request_id": request_id,
        "status": "completed",
        "mock": mock,
        "inference_backend": backend,
        "ended_at": "2026-12-01T00:00:00+00:00",
    }
    if usage is not None:
        payload["usage"] = usage
    return f"event: completed\ndata: {json.dumps(payload)}\n\n"


def build_adapter(
    tmp_path: Path,
    handler,
    **config_overrides: object,
) -> RemoteGpuRuntimeAdapter:
    config = build_config(tmp_path, **config_overrides)

    def mock_client(**kwargs: object) -> httpx.Client:
        assert kwargs["verify"] == str(config.ca_bundle_file)
        assert kwargs["trust_env"] is False
        return _REAL_HTTPX_CLIENT(
            transport=httpx.MockTransport(handler),
            timeout=kwargs["timeout"],
            trust_env=False,
        )

    with patch("drx.runtime.remote_gpu.httpx.Client", new=mock_client):
        return RemoteGpuRuntimeAdapter(config, auth_token=_TEST_TOKEN)


def test_remote_sse_completes_and_records_non_mock_metadata(tmp_path: Path) -> None:
    calls: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        body = json.loads(request.content)
        request_id = str(UUID(body["request_id"]))
        assert request.url.path == "/api/v1/inference/stream"
        assert request.headers["authorization"] == f"Bearer {_TEST_TOKEN}"
        assert request.headers["accept"] == "text/event-stream"
        assert body["model"] == "qwen2.5-coder:3b"
        stream = (
            started(request_id, mock=False, backend="ollama")
            + token(request_id, "hello ")
            + token(request_id, "gpu")
            + completed(
                request_id,
                mock=False,
                backend="ollama",
                usage={"prompt_tokens": 8, "completion_tokens": 2},
            )
        )
        return httpx.Response(
            200,
            content=stream,
            headers={"content-type": "text/event-stream"},
        )

    adapter = build_adapter(tmp_path, respond)
    assert adapter.generate("write a program") == "hello gpu"
    evidence = adapter.last_execution_metadata
    assert evidence["runtime_type"] == "remote_gpu"
    assert evidence["transport"] == "https"
    assert evidence["stream"] == "sse"
    assert evidence["mock"] is False
    assert evidence["inference_backend"] == "ollama"
    assert evidence["token_usage"] == {"prompt_tokens": 8, "completion_tokens": 2}
    assert len(calls) == 1
    adapter.shutdown()


def test_remote_metrics_normalize_node_gpu_and_backend_telemetry(
    tmp_path: Path,
) -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/metrics":
            return httpx.Response(
                200,
                json={
                    "active_jobs": 0,
                    "hardware": {
                        "nvidia": {
                            "devices": [
                                {
                                    "name": "NVIDIA RTX A400",
                                    "memory_total_mib": 4096,
                                    "memory_free_mib": 3072,
                                    "utilization_percent": 31,
                                }
                            ]
                        }
                    },
                },
            )
        if request.url.path == "/api/v1/capabilities":
            return httpx.Response(
                200,
                json={
                    "mock": False,
                    "inference_backend": "ollama",
                    "max_concurrent_jobs": 1,
                    "max_context_tokens": 32768,
                    "context_probe_error": None,
                    "capabilities": ["text-generation", "streaming"],
                },
            )
        if request.url.path == "/api/v1/models":
            return httpx.Response(
                200,
                json={"models": [{"id": "qwen2.5-coder:3b"}]},
            )
        raise AssertionError(f"unexpected contract path: {request.url.path}")

    adapter = build_adapter(tmp_path, respond)
    try:
        metrics = adapter.metrics()
        assert metrics.mock is False
        assert metrics.inference_backend == "ollama"
        assert metrics.model_inventory == ("qwen2.5-coder:3b",)
        assert metrics.active_requests == 0
        assert metrics.concurrency_limit == 1
        assert metrics.max_context_tokens == 32768
        assert metrics.gpu_devices[0].model == "NVIDIA RTX A400"
        assert metrics.gpu_devices[0].total_vram_bytes == 4 * 1024**3
        assert metrics.gpu_devices[0].available_vram_bytes == 3 * 1024**3
        assert metrics.gpu_devices[0].utilization_percent == 31
    finally:
        adapter.shutdown()


def test_remote_mock_status_uses_configured_model_when_capabilities_are_unknown(
    tmp_path: Path,
) -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/health":
            return httpx.Response(
                200,
                json={"status": "ok", "node_id": "Node-002"},
            )
        if request.url.path == "/api/v1/capabilities":
            return httpx.Response(
                200,
                json={
                    "mock": None,
                    "inference_backend": "ollama",
                    "max_concurrent_jobs": 1,
                },
            )
        if request.url.path == "/api/v1/metrics":
            return httpx.Response(200, json={"active_jobs": 0, "hardware": {}})
        if request.url.path == "/api/v1/models":
            return httpx.Response(
                200,
                json={
                    "models": [
                        {
                            "id": "qwen2.5-coder:3b",
                            "mock": False,
                            "backend": "ollama",
                        }
                    ]
                },
            )
        raise AssertionError(f"unexpected contract path: {request.url.path}")

    adapter = build_adapter(tmp_path, respond)
    try:
        details = adapter.get_runtime_details()
        metrics = adapter.metrics()
        assert details["mock"] is False
        assert metrics.mock is False
        assert metrics.inference_backend == "ollama"
    finally:
        adapter.shutdown()


def test_remote_mock_capability_true_overrides_model_metadata(
    tmp_path: Path,
) -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/metrics":
            return httpx.Response(200, json={"active_jobs": 0, "hardware": {}})
        if request.url.path == "/api/v1/capabilities":
            return httpx.Response(
                200,
                json={"mock": True, "inference_backend": "mock"},
            )
        if request.url.path == "/api/v1/models":
            return httpx.Response(
                200,
                json={"models": [{"id": "qwen2.5-coder:3b", "mock": False}]},
            )
        raise AssertionError(f"unexpected contract path: {request.url.path}")

    adapter = build_adapter(tmp_path, respond)
    try:
        assert adapter.metrics().mock is True
    finally:
        adapter.shutdown()


def test_mock_sse_remains_explicitly_mock(tmp_path: Path) -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        request_id = json.loads(request.content)["request_id"]
        stream = (
            started(
                request_id,
                mock=True,
                backend="mock",
                model="mock-only-v1",
            )
            + token(request_id, "MOCK ONLY")
            + completed(request_id, mock=True, backend="mock")
        )
        return httpx.Response(
            200,
            content=stream,
            headers={"content-type": "text/event-stream"},
        )

    adapter = build_adapter(tmp_path, respond, model_id="mock-only-v1")
    assert adapter.generate("synthetic") == "MOCK ONLY"
    assert adapter.last_execution_metadata["mock"] is True
    assert adapter.last_execution_metadata["inference_backend"] == "mock"
    assert adapter.last_execution_metadata["token_usage"] is None
    adapter.shutdown()


def test_invalid_remote_usage_is_not_written_to_evidence(tmp_path: Path) -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        request_id = json.loads(request.content)["request_id"]
        stream = (
            started(request_id, mock=False, backend="ollama")
            + completed(
                request_id,
                mock=False,
                backend="ollama",
                usage={"prompt_tokens": True, "completion_tokens": 2},
            )
        )
        return httpx.Response(
            200,
            content=stream,
            headers={"content-type": "text/event-stream"},
        )

    adapter = build_adapter(tmp_path, respond)
    assert adapter.generate("synthetic") == ""
    assert adapter.last_execution_metadata["token_usage"] is None
    adapter.shutdown()


def test_sse_interruption_and_malformed_event_fail_closed(tmp_path: Path) -> None:
    cancel_calls = 0

    def interrupted(request: httpx.Request) -> httpx.Response:
        nonlocal cancel_calls
        if request.url.path.endswith("/cancel"):
            cancel_calls += 1
            return httpx.Response(200, json={"cancelled": True})
        request_id = json.loads(request.content)["request_id"]
        stream = started(request_id, mock=False, backend="ollama") + token(
            request_id,
            "partial",
        )
        return httpx.Response(
            200,
            content=stream,
            headers={"content-type": "text/event-stream"},
        )

    adapter = build_adapter(tmp_path, interrupted)
    with pytest.raises(RemoteGpuNodeError, match="before a completed event"):
        adapter.generate("synthetic")
    assert cancel_calls == 1
    assert adapter.last_execution_metadata["completion_status"] == "error"
    adapter.shutdown()

    def malformed(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/cancel"):
            return httpx.Response(200, json={"cancelled": True})
        request_id = json.loads(request.content)["request_id"]
        stream = started(request_id, mock=False, backend="ollama")
        stream += "event: token\ndata: {not-json}\n\n"
        return httpx.Response(
            200,
            content=stream,
            headers={"content-type": "text/event-stream"},
        )

    adapter = build_adapter(tmp_path, malformed)
    with pytest.raises(RemoteGpuNodeError, match="malformed JSON"):
        adapter.generate("synthetic")
    adapter.shutdown()


def test_stream_close_requests_remote_cancellation(tmp_path: Path) -> None:
    cancel_calls = 0

    def respond(request: httpx.Request) -> httpx.Response:
        nonlocal cancel_calls
        if request.url.path.endswith("/cancel"):
            cancel_calls += 1
            return httpx.Response(200, json={"cancelled": True})
        request_id = json.loads(request.content)["request_id"]
        stream = (
            started(request_id, mock=False, backend="ollama")
            + token(request_id, "partial")
        )
        return httpx.Response(
            200,
            content=stream,
            headers={"content-type": "text/event-stream"},
        )

    adapter = build_adapter(tmp_path, respond)
    generator = adapter.stream_generate("synthetic")
    assert next(generator) == "partial"
    generator.close()
    assert cancel_calls == 1
    assert adapter.last_execution_metadata["completion_status"] == "cancelled"
    adapter.shutdown()


def test_timeout_and_remote_error_are_classified(tmp_path: Path) -> None:
    cancel_calls = 0

    def timeout(request: httpx.Request) -> httpx.Response:
        nonlocal cancel_calls
        if request.url.path.endswith("/cancel"):
            cancel_calls += 1
            return httpx.Response(200, json={"cancelled": True})
        raise httpx.ReadTimeout("isolated stream timeout")

    adapter = build_adapter(
        tmp_path,
        timeout,
        read_timeout_seconds=0.01,
    )
    with pytest.raises(RemoteGpuInferenceTimeout):
        adapter.generate("synthetic")
    assert cancel_calls == 1
    adapter.shutdown()

    def remote_error(request: httpx.Request) -> httpx.Response:
        request_id = json.loads(request.content)["request_id"]
        event = started(request_id, mock=False, backend="ollama")
        payload = {
            "request_id": request_id,
            "error_classification": "model_not_found",
        }
        event += (
            "event: error\n"
            f"data: {json.dumps(payload)}\n\n"
        )
        return httpx.Response(
            200,
            content=event,
            headers={"content-type": "text/event-stream"},
        )

    adapter = build_adapter(tmp_path, remote_error)
    with pytest.raises(RemoteGpuNodeError, match="model_not_found"):
        adapter.generate("synthetic")
    assert adapter.last_execution_metadata["error_classification"] == "model_not_found"
    adapter.shutdown()


def test_tls_failure_auth_http_errors_and_unavailable_node_fail_closed(
    tmp_path: Path,
) -> None:
    def tls_failure(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("certificate verify failed")

    adapter = build_adapter(tmp_path, tls_failure)
    with pytest.raises(RemoteGpuConnectionError):
        adapter.connect()
    adapter.shutdown()

    def unauthorized(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(401)

    adapter = build_adapter(tmp_path, unauthorized)
    with pytest.raises(RemoteGpuHttpError) as error:
        adapter.connect()
    assert error.value.status_code == 401
    adapter.shutdown()

    def unavailable(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("node unavailable")

    adapter = build_adapter(tmp_path, unavailable)
    with pytest.raises(RemoteGpuConnectionError):
        adapter.connect()
    adapter.shutdown()


def test_remote_config_requires_https_private_ip_port_and_ca(tmp_path: Path) -> None:
    ca_bundle = tmp_path / "ca.pem"
    ca_bundle.write_text("test-only", encoding="utf-8")
    with pytest.raises(ValueError, match="base HTTPS URL"):
        RemoteGpuNodeConfig(endpoint="http://192.168.2.2:8765", ca_bundle_file=ca_bundle)
    with pytest.raises(ValueError, match="private IPv4 address"):
        RemoteGpuNodeConfig(endpoint="https://example.com:8765", ca_bundle_file=ca_bundle)
    with pytest.raises(ValueError, match="private IPv4 address"):
        RemoteGpuNodeConfig(endpoint="https://127.0.0.1:8765", ca_bundle_file=ca_bundle)
    with pytest.raises(ValueError, match="TCP port 8765"):
        RemoteGpuNodeConfig(endpoint="https://192.168.2.2:11434", ca_bundle_file=ca_bundle)
    with pytest.raises(ValueError, match="trusted CA bundle"):
        RemoteGpuNodeConfig(
            endpoint="https://192.168.2.2:8765",
            ca_bundle_file=tmp_path / "missing-ca.pem",
        )
