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
    RemoteGpuJobError,
    RemoteGpuNodeConfig,
    RemoteGpuNodeError,
    RemoteGpuRuntimeAdapter,
)

_TEST_TOKEN = secrets.token_urlsafe(32)
_REAL_HTTPX_CLIENT = httpx.Client
_JOB_ID = "7f0d7f0f-68b5-4321-9c95-8dbde43d9910"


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


def job_payload(
    request_id: str,
    *,
    job_id: str = _JOB_ID,
    status: str = "QUEUED",
    model: str = "qwen2.5-coder:3b",
    mock: bool = False,
    backend: str = "ollama",
    response: str | None = None,
    usage: dict[str, object] | None = None,
    error_code: str | None = None,
    duration_ms: int | None = None,
    done: bool | None = None,
    done_reason: str | None = None,
    completion_status: str | None = None,
) -> dict[str, object]:
    if status == "COMPLETED":
        if done is None:
            done = True
        if done_reason is None and backend == "ollama":
            done_reason = "stop"
        if completion_status is None:
            completion_status = "completed"
    return {
        "request_id": request_id,
        "job_id": job_id,
        "status": status,
        "model": model,
        "response": response,
        "usage": usage,
        "done": done,
        "done_reason": done_reason,
        "completion_status": completion_status,
        "metrics": {
            "duration_ms": duration_ms,
            "gpu_memory_used_mib": None,
            "resource_metrics_available": False,
        },
        "mock": mock,
        "inference_backend": backend,
        "error_code": error_code,
        "created_at": "2026-12-01T00:00:00+00:00",
        "started_at": (
            "2026-12-01T00:00:01+00:00" if status != "QUEUED" else None
        ),
        "completed_at": (
            "2026-12-01T00:00:02+00:00"
            if status in {"COMPLETED", "FAILED", "CANCELLED", "TIMEOUT"}
            else None
        ),
    }


def token_event(text: str) -> str:
    return f"event: token\ndata: {json.dumps({'text': text})}\n\n"


def complete_event(payload: dict[str, object]) -> str:
    return f"event: complete\ndata: {json.dumps(payload)}\n\n"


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
        adapter = RemoteGpuRuntimeAdapter(config, auth_token=_TEST_TOKEN)
    # Simulate a prior protocol negotiation so completion-focused tests do not
    # need to serve /api/v1/capabilities.
    adapter._protocol_version = 2
    return adapter


def test_remote_job_sse_completes_and_records_real_backend_metadata(
    tmp_path: Path,
) -> None:
    calls: list[httpx.Request] = []
    request_ids: list[str] = []

    def respond(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        assert request.headers["authorization"] == f"Bearer {_TEST_TOKEN}"
        if request.method == "POST" and request.url.path == "/api/v1/inference":
            body = json.loads(request.content)
            request_id = str(UUID(body["request_id"]))
            request_ids.append(request_id)
            assert request.headers["content-type"] == "application/json"
            assert body["model"] == "qwen2.5-coder:3b"
            assert body["prompt"] == "write a program"
            return httpx.Response(
                202,
                json=job_payload(request_id),
            )
        if request.method == "GET" and request.url.path == f"/api/v1/jobs/{_JOB_ID}/stream":
            request_id = request_ids[-1]
            assert request.headers["accept"] == "text/event-stream"
            completed = job_payload(
                request_id,
                job_id=_JOB_ID,
                status="COMPLETED",
                response="hello gpu",
                usage={"prompt_tokens": 8, "completion_tokens": 2},
                duration_ms=154,
            )
            stream = (
                token_event("hello ")
                + token_event("gpu")
                + complete_event(completed)
            )
            return httpx.Response(
                200,
                content=stream,
                headers={"content-type": "text/event-stream"},
            )
        raise AssertionError(f"unexpected contract request: {request.method} {request.url.path}")

    adapter = build_adapter(tmp_path, respond)
    try:
        assert adapter.generate("write a program") == "hello gpu"
        evidence = adapter.last_execution_metadata
        assert evidence["runtime_type"] == "remote_gpu"
        assert evidence["transport"] == "https"
        assert evidence["stream"] == "sse"
        assert evidence["request_id"] == request_ids[0]
        assert evidence["job_id"] == _JOB_ID
        assert evidence["mock"] is False
        assert evidence["inference_backend"] == "ollama"
        assert evidence["token_usage"] == {
            "prompt_tokens": 8,
            "completion_tokens": 2,
        }
        assert evidence["duration_ms"] == 154
        assert [request.url.path for request in calls] == [
            "/api/v1/inference",
            f"/api/v1/jobs/{_JOB_ID}/stream",
        ]
    finally:
        adapter.shutdown()


def test_submission_rejects_missing_job_id(tmp_path: Path) -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        payload = job_payload(body["request_id"])
        payload.pop("job_id")
        return httpx.Response(202, json=payload)

    adapter = build_adapter(tmp_path, respond)
    try:
        with pytest.raises(RemoteGpuNodeError, match="valid job ID"):
            adapter.generate("synthetic")
        assert adapter.last_execution_metadata["completion_status"] == "error"
    finally:
        adapter.shutdown()


@pytest.mark.parametrize("status_code", [401, 404])
def test_submission_http_errors_are_explicit(
    tmp_path: Path,
    status_code: int,
) -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/v1/inference"
        assert request.headers["authorization"] == f"Bearer {_TEST_TOKEN}"
        return httpx.Response(status_code)

    adapter = build_adapter(tmp_path, respond)
    try:
        with pytest.raises(RemoteGpuHttpError) as error:
            adapter.generate("synthetic")
        assert error.value.status_code == status_code
        assert "/api/v1/inference" in str(error.value)
    finally:
        adapter.shutdown()


def test_stream_http_404_cancels_the_submitted_job(tmp_path: Path) -> None:
    cancel_calls: list[str] = []

    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/inference":
            request_id = json.loads(request.content)["request_id"]
            return httpx.Response(202, json=job_payload(request_id))
        if request.url.path.endswith("/stream"):
            return httpx.Response(404)
        if request.url.path.endswith("/cancel"):
            cancel_calls.append(request.url.path)
            request_id = request.url.path.split("/")[-2]
            return httpx.Response(
                200,
                json=job_payload(request_id, status="CANCELLED"),
            )
        raise AssertionError(f"unexpected contract request: {request.url.path}")

    adapter = build_adapter(tmp_path, respond)
    try:
        with pytest.raises(RemoteGpuHttpError) as error:
            adapter.generate("synthetic")
        assert error.value.status_code == 404
        assert error.value.endpoint == f"/api/v1/jobs/{_JOB_ID}/stream"
        assert cancel_calls == [f"/api/v1/jobs/{_JOB_ID}/cancel"]
    finally:
        adapter.shutdown()


def test_completed_http_response_with_failed_job_is_not_success(
    tmp_path: Path,
) -> None:
    request_ids: list[str] = []

    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/inference":
            request_id = json.loads(request.content)["request_id"]
            request_ids.append(request_id)
            return httpx.Response(202, json=job_payload(request_id))
        if request.url.path.endswith("/stream"):
            request_id = request_ids[-1]
            failed = job_payload(
                request_id,
                status="FAILED",
                error_code="INFERENCE_RUNTIME_ERROR",
            )
            return httpx.Response(
                200,
                content=complete_event(failed),
                headers={"content-type": "text/event-stream"},
            )
        raise AssertionError(f"unexpected contract request: {request.url.path}")

    adapter = build_adapter(tmp_path, respond)
    try:
        with pytest.raises(RemoteGpuJobError, match="status FAILED"):
            adapter.generate("synthetic")
        evidence = adapter.last_execution_metadata
        assert evidence["completion_status"] == "error"
        assert evidence["error_classification"] == "INFERENCE_RUNTIME_ERROR"
    finally:
        adapter.shutdown()


def test_completion_cannot_switch_from_real_to_mock(tmp_path: Path) -> None:
    request_ids: list[str] = []

    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/inference":
            request_id = json.loads(request.content)["request_id"]
            request_ids.append(request_id)
            return httpx.Response(202, json=job_payload(request_id))
        if request.url.path.endswith("/stream"):
            mocked = job_payload(
                request_ids[-1],
                status="COMPLETED",
                mock=True,
                backend="mock",
                response="not real",
            )
            return httpx.Response(
                200,
                content=token_event("not real") + complete_event(mocked),
                headers={"content-type": "text/event-stream"},
            )
        raise AssertionError(f"unexpected contract request: {request.url.path}")

    adapter = build_adapter(tmp_path, respond)
    try:
        with pytest.raises(RemoteGpuNodeError, match="metadata did not match"):
            adapter.generate("synthetic")
        assert adapter.last_execution_metadata["completion_status"] == "error"
        assert adapter.last_execution_metadata["mock"] is False
        assert adapter.last_execution_metadata["inference_backend"] == "ollama"
    finally:
        adapter.shutdown()


def test_request_id_must_match_submitted_job(tmp_path: Path) -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/inference":
            request_id = json.loads(request.content)["request_id"]
            return httpx.Response(202, json=job_payload(request_id))
        if request.url.path.endswith("/stream"):
            mismatched = job_payload(
                str(UUID(int=1)),
                status="COMPLETED",
                response="",
            )
            return httpx.Response(
                200,
                content=complete_event(mismatched),
                headers={"content-type": "text/event-stream"},
            )
        if request.url.path.endswith("/cancel"):
            request_id = json.loads(request.content).get("request_id", "")
            return httpx.Response(200, json=job_payload(request_id, status="CANCELLED"))
        raise AssertionError(f"unexpected contract request: {request.url.path}")

    adapter = build_adapter(tmp_path, respond)
    try:
        with pytest.raises(RemoteGpuNodeError, match="request identity"):
            adapter.generate("synthetic")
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


def test_mock_job_sse_remains_explicitly_mock(tmp_path: Path) -> None:
    request_ids: list[str] = []

    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/inference":
            request_id = json.loads(request.content)["request_id"]
            request_ids.append(request_id)
            return httpx.Response(
                202,
                json=job_payload(
                    request_id,
                    model="mock-only-v1",
                    mock=True,
                    backend="mock",
                ),
            )
        if request.url.path.endswith("/stream"):
            request_id = request_ids[-1]
            done = job_payload(
                request_id,
                model="mock-only-v1",
                status="COMPLETED",
                mock=True,
                backend="mock",
                response="MOCK ONLY",
            )
            return httpx.Response(
                200,
                content=token_event("MOCK ONLY") + complete_event(done),
                headers={"content-type": "text/event-stream"},
            )
        raise AssertionError(f"unexpected contract path: {request.url.path}")

    adapter = build_adapter(tmp_path, respond, model_id="mock-only-v1")
    try:
        assert adapter.generate("synthetic") == "MOCK ONLY"
        assert adapter.last_execution_metadata["mock"] is True
        assert adapter.last_execution_metadata["inference_backend"] == "mock"
        assert adapter.last_execution_metadata["token_usage"] is None
    finally:
        adapter.shutdown()


def test_invalid_remote_usage_is_not_written_to_evidence(
    tmp_path: Path,
) -> None:
    request_ids: list[str] = []

    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/inference":
            request_id = json.loads(request.content)["request_id"]
            request_ids.append(request_id)
            return httpx.Response(202, json=job_payload(request_id))
        if request.url.path.endswith("/stream"):
            request_id = request_ids[-1]
            done = job_payload(
                request_id,
                status="COMPLETED",
                response="",
                usage={"prompt_tokens": True, "completion_tokens": 2},
            )
            return httpx.Response(
                200,
                content=complete_event(done),
                headers={"content-type": "text/event-stream"},
            )
        raise AssertionError(f"unexpected contract path: {request.url.path}")

    adapter = build_adapter(tmp_path, respond)
    try:
        assert adapter.generate("synthetic") == ""
        assert adapter.last_execution_metadata["token_usage"] is None
    finally:
        adapter.shutdown()


def test_sse_interruption_and_malformed_event_fail_closed(
    tmp_path: Path,
) -> None:
    cancel_calls = 0

    def interrupted(request: httpx.Request) -> httpx.Response:
        nonlocal cancel_calls
        if request.url.path == "/api/v1/inference":
            request_id = json.loads(request.content)["request_id"]
            return httpx.Response(202, json=job_payload(request_id))
        if request.url.path.endswith("/stream"):
            return httpx.Response(
                200,
                content=token_event("partial"),
                headers={"content-type": "text/event-stream"},
            )
        if request.url.path.endswith("/cancel"):
            cancel_calls += 1
            request_id = request.url.path.split("/")[-2]
            return httpx.Response(
                200,
                json=job_payload(request_id, status="CANCELLED"),
            )
        raise AssertionError(f"unexpected contract request: {request.url.path}")

    adapter = build_adapter(tmp_path, interrupted)
    try:
        with pytest.raises(RemoteGpuNodeError, match="before a completed event"):
            adapter.generate("synthetic")
        assert cancel_calls == 1
        assert adapter.last_execution_metadata["completion_status"] == "error"
    finally:
        adapter.shutdown()

    def malformed(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/inference":
            request_id = json.loads(request.content)["request_id"]
            return httpx.Response(202, json=job_payload(request_id))
        if request.url.path.endswith("/stream"):
            return httpx.Response(
                200,
                content="event: token\ndata: {not-json}\n\n",
                headers={"content-type": "text/event-stream"},
            )
        if request.url.path.endswith("/cancel"):
            request_id = request.url.path.split("/")[-2]
            return httpx.Response(
                200,
                json=job_payload(request_id, status="CANCELLED"),
            )
        raise AssertionError(f"unexpected contract request: {request.url.path}")

    adapter = build_adapter(tmp_path, malformed)
    try:
        with pytest.raises(RemoteGpuNodeError, match="malformed JSON"):
            adapter.generate("synthetic")
    finally:
        adapter.shutdown()


def test_stream_close_requests_job_cancellation(tmp_path: Path) -> None:
    cancel_calls = 0

    def respond(request: httpx.Request) -> httpx.Response:
        nonlocal cancel_calls
        if request.url.path == "/api/v1/inference":
            request_id = json.loads(request.content)["request_id"]
            return httpx.Response(202, json=job_payload(request_id))
        if request.url.path.endswith("/stream"):
            return httpx.Response(
                200,
                content=token_event("partial"),
                headers={"content-type": "text/event-stream"},
            )
        if request.url.path.endswith("/cancel"):
            cancel_calls += 1
            request_id = request.url.path.split("/")[-2]
            return httpx.Response(
                200,
                json=job_payload(request_id, status="CANCELLED"),
            )
        raise AssertionError(f"unexpected contract request: {request.url.path}")

    adapter = build_adapter(tmp_path, respond)
    try:
        generator = adapter.stream_generate("synthetic")
        assert next(generator) == "partial"
        generator.close()
        assert cancel_calls == 1
        assert adapter.last_execution_metadata["completion_status"] == "cancelled"
    finally:
        adapter.shutdown()


def test_explicit_cancel_uses_submitted_job_id(tmp_path: Path) -> None:
    cancel_calls: list[str] = []
    request_ids: list[str] = []

    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/inference":
            request_id = json.loads(request.content)["request_id"]
            request_ids.append(request_id)
            return httpx.Response(202, json=job_payload(request_id))
        if request.url.path.endswith("/stream"):
            request_id = request_ids[-1]
            cancelled = job_payload(
                request_id,
                status="CANCELLED",
                error_code="CANCELLED_BY_REQUEST",
            )
            return httpx.Response(
                200,
                content=token_event("partial") + complete_event(cancelled),
                headers={"content-type": "text/event-stream"},
            )
        if request.url.path.endswith("/cancel"):
            cancel_calls.append(request.url.path)
            request_id = request.url.path.split("/")[-2]
            return httpx.Response(
                200,
                json=job_payload(request_id, status="CANCELLED"),
            )
        raise AssertionError(f"unexpected contract request: {request.url.path}")

    adapter = build_adapter(tmp_path, respond)
    try:
        generator = adapter.stream_generate("synthetic")
        assert next(generator) == "partial"
        assert adapter.cancel(request_ids[0]) is True
        assert cancel_calls == [f"/api/v1/jobs/{_JOB_ID}/cancel"]
        with pytest.raises(RemoteGpuJobError, match="status CANCELLED"):
            next(generator)
    finally:
        adapter.shutdown()


def test_timeout_and_remote_error_are_classified(tmp_path: Path) -> None:
    cancel_calls = 0

    def timeout(request: httpx.Request) -> httpx.Response:
        nonlocal cancel_calls
        if request.url.path == "/api/v1/inference":
            request_id = json.loads(request.content)["request_id"]
            return httpx.Response(202, json=job_payload(request_id))
        if request.url.path.endswith("/stream"):
            raise httpx.ReadTimeout("isolated stream timeout")
        if request.url.path.endswith("/cancel"):
            cancel_calls += 1
            request_id = request.url.path.split("/")[-2]
            return httpx.Response(
                200,
                json=job_payload(request_id, status="CANCELLED"),
            )
        raise AssertionError(f"unexpected contract request: {request.url.path}")

    adapter = build_adapter(
        tmp_path,
        timeout,
        read_timeout_seconds=0.01,
    )
    try:
        with pytest.raises(RemoteGpuInferenceTimeout):
            adapter.generate("synthetic")
        assert cancel_calls == 1
    finally:
        adapter.shutdown()

    def remote_error(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/inference":
            request_id = json.loads(request.content)["request_id"]
            request_ids.append(request_id)
            return httpx.Response(202, json=job_payload(request_id))
        if request.url.path.endswith("/stream"):
            request_id = request_ids[-1]
            event = {
                "request_id": request_id,
                "job_id": _JOB_ID,
                "error_classification": "model_not_found",
            }
            stream = f"event: error\ndata: {json.dumps(event)}\n\n"
            return httpx.Response(
                200,
                content=stream,
                headers={"content-type": "text/event-stream"},
            )
        raise AssertionError(f"unexpected contract request: {request.url.path}")

    request_ids: list[str] = []
    adapter = build_adapter(tmp_path, remote_error)
    try:
        with pytest.raises(RemoteGpuJobError, match="model_not_found"):
            adapter.generate("synthetic")
        assert adapter.last_execution_metadata["error_classification"] == "model_not_found"
    finally:
        adapter.shutdown()


def test_tls_failure_auth_http_errors_and_unavailable_node_fail_closed(
    tmp_path: Path,
) -> None:
    def tls_failure(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("certificate verify failed")

    adapter = build_adapter(tmp_path, tls_failure)
    try:
        with pytest.raises(RemoteGpuConnectionError):
            adapter.connect()
    finally:
        adapter.shutdown()

    def unauthorized(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(401)

    adapter = build_adapter(tmp_path, unauthorized)
    try:
        with pytest.raises(RemoteGpuHttpError) as error:
            adapter.connect()
        assert error.value.status_code == 401
    finally:
        adapter.shutdown()

    def unavailable(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("node unavailable")

    adapter = build_adapter(tmp_path, unavailable)
    try:
        with pytest.raises(RemoteGpuConnectionError):
            adapter.connect()
    finally:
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
