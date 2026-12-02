import json
from collections.abc import Iterator
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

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

TOKEN = "isolated-test-token-" + ("x" * 40)
JOB_ID = str(uuid4())
MODEL_ID = "qwen2.5-coder:3b"
_REAL_HTTPX_CLIENT = httpx.Client


def build_config(tmp_path: Path, **overrides: object) -> RemoteGpuNodeConfig:
    ca_bundle = tmp_path / "trusted-ca.pem"
    ca_bundle.write_text("test-only CA placeholder", encoding="utf-8")
    values: dict[str, object] = {
        "endpoint": "https://192.168.2.85:8765",
        "ca_bundle_file": ca_bundle,
        "model_id": MODEL_ID,
        "read_timeout_seconds": 0.1,
        "job_timeout_seconds": 1,
        "max_tokens": 4096,
        "temperature": 0.1,
    }
    values.update(overrides)
    return RemoteGpuNodeConfig.model_validate(values)


def build_adapter(
    tmp_path: Path,
    handler,
    **config_overrides: object,
) -> RemoteGpuRuntimeAdapter:
    config = build_config(tmp_path, **config_overrides)

    def mock_client(**kwargs: object) -> httpx.Client:
        assert kwargs["verify"] == str(config.ca_bundle_file)
        assert kwargs["trust_env"] is False
        timeout = kwargs["timeout"]
        assert isinstance(timeout, httpx.Timeout)
        return _REAL_HTTPX_CLIENT(
            transport=httpx.MockTransport(handler),
            timeout=timeout,
            trust_env=False,
        )

    with patch("drx.runtime.remote_gpu.httpx.Client", new=mock_client):
        return RemoteGpuRuntimeAdapter(config, auth_token=TOKEN)


def job_payload(
    request_id: str,
    *,
    model: str = MODEL_ID,
    status: str = "QUEUED",
    response: str | None = None,
    mock: bool = False,
    inference_backend: str = "ollama",
) -> dict[str, object]:
    payload: dict[str, object] = {
        "request_id": request_id,
        "job_id": JOB_ID,
        "model": model,
        "status": status,
        "mock": mock,
        "inference_backend": inference_backend,
    }
    if response is not None:
        payload["response"] = response
    return payload


def sse_response(events: list[tuple[str, dict[str, object]]]) -> httpx.Response:
    body = "".join(f"event: {event}\ndata: {json.dumps(payload)}\n\n" for event, payload in events)
    return httpx.Response(
        200,
        headers={"content-type": "text/event-stream; charset=utf-8"},
        content=body,
    )


def test_remote_adapter_reads_health_capabilities_metrics_and_models(
    tmp_path: Path,
) -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"] == f"Bearer {TOKEN}"
        if request.url.path.endswith("/health"):
            return httpx.Response(
                200,
                json={"status": "ok", "node_id": "Node-002", "mock_only": False},
            )
        if request.url.path.endswith("/capabilities"):
            return httpx.Response(
                200,
                json={"hardware": {"nvidia": {"devices": [{"name": "NVIDIA RTX A400"}]}}},
            )
        if request.url.path.endswith("/metrics"):
            return httpx.Response(200, json={"state": "ONLINE"})
        return httpx.Response(200, json={"models": [{"id": MODEL_ID, "mock": False}]})

    adapter = build_adapter(tmp_path, respond)
    assert adapter.connect()["node_id"] == "Node-002"
    assert adapter.health_check()
    capabilities = adapter.get_capabilities()
    devices = capabilities["hardware"]["nvidia"]["devices"]
    assert devices[0]["name"] == "NVIDIA RTX A400"
    assert adapter.get_metrics()["state"] == "ONLINE"
    assert adapter.list_models()[0]["mock"] is False
    adapter.shutdown()


def test_remote_adapter_submits_and_streams_real_ollama_completion(
    tmp_path: Path,
) -> None:
    requests: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        assert request.headers["authorization"] == f"Bearer {TOKEN}"
        if request.method == "POST" and request.url.path == "/api/v1/inference":
            body = json.loads(request.content)
            assert body["model"] == MODEL_ID
            assert body["max_tokens"] == 4096
            assert body["temperature"] == 0.1
            request_id = body["request_id"]
            return httpx.Response(
                202,
                json=job_payload(request_id),
            )
        assert request.method == "GET"
        assert request.url.path == f"/api/v1/jobs/{JOB_ID}/stream"
        assert request.headers["accept"] == "text/event-stream"
        submit_body = json.loads(requests[0].content)
        request_id = submit_body["request_id"]
        result = "def add(a, b):\n    return a + b\n"
        return sse_response(
            [
                ("started", {"request_id": request_id, "job_id": JOB_ID}),
                (
                    "token",
                    {"request_id": request_id, "job_id": JOB_ID, "text": "def add(a, b):\n"},
                ),
                (
                    "delta",
                    {"request_id": request_id, "job_id": JOB_ID, "delta": "    return a + b\n"},
                ),
                ("complete", job_payload(request_id, status="COMPLETED", response=result)),
            ]
        )

    adapter = build_adapter(tmp_path, respond)
    result = adapter.generate("Write a safe add function")
    assert result == "def add(a, b):\n    return a + b\n"
    assert [request.url.path for request in requests] == [
        "/api/v1/inference",
        f"/api/v1/jobs/{JOB_ID}/stream",
    ]
    assert all(
        "/api/v1/jobs/" not in request.url.path or request.url.path.endswith("/stream")
        for request in requests
    )
    adapter.shutdown()


def test_remote_adapter_requires_job_id_and_matching_request_id(tmp_path: Path) -> None:
    def missing_job_id(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        payload = job_payload(body["request_id"])
        payload.pop("job_id")
        return httpx.Response(202, json=payload)

    adapter = build_adapter(tmp_path, missing_job_id)
    with pytest.raises(RemoteGpuNodeError, match="valid job ID"):
        adapter.submit("prompt")
    adapter.shutdown()

    def mismatched_request_id(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(202, json=job_payload(str(uuid4())))

    adapter = build_adapter(tmp_path, mismatched_request_id)
    with pytest.raises(RemoteGpuNodeError, match="request identity"):
        adapter.submit("prompt")
    adapter.shutdown()


def test_remote_adapter_rejects_mock_result_for_real_model(tmp_path: Path) -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        return httpx.Response(
            202,
            json=job_payload(
                body["request_id"],
                mock=True,
                inference_backend="mock",
            ),
        )

    adapter = build_adapter(tmp_path, respond)
    with pytest.raises(RemoteGpuNodeError, match="backend did not match"):
        adapter.generate("prompt")
    adapter.shutdown()


def test_remote_adapter_keeps_explicit_mock_model_marked_mock(tmp_path: Path) -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            body = json.loads(request.content)
            return httpx.Response(
                202,
                json=job_payload(
                    body["request_id"],
                    model="mock-only-v1",
                    mock=True,
                    inference_backend="mock",
                ),
            )
        body = json.loads(requests[0].content)
        request_id = body["request_id"]
        result = "MOCK ONLY: isolated contract test"
        return sse_response(
            [
                (
                    "token",
                    {
                        "request_id": request_id,
                        "job_id": JOB_ID,
                        "text": result,
                    },
                ),
                (
                    "complete",
                    job_payload(
                        request_id,
                        model="mock-only-v1",
                        status="COMPLETED",
                        response=result,
                        mock=True,
                        inference_backend="mock",
                    ),
                ),
            ]
        )

    requests: list[httpx.Request] = []

    def capture(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return respond(request)

    adapter = build_adapter(tmp_path, capture, model_id="mock-only-v1")
    assert adapter.generate("explicit mock test") == "MOCK ONLY: isolated contract test"
    adapter.shutdown()


@pytest.mark.parametrize("status_code", [401, 404])
def test_remote_adapter_surfaces_stream_http_errors(
    tmp_path: Path,
    status_code: int,
) -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            body = json.loads(request.content)
            return httpx.Response(202, json=job_payload(body["request_id"]))
        return httpx.Response(status_code)

    adapter = build_adapter(tmp_path, respond)
    with pytest.raises(RemoteGpuHttpError) as error:
        adapter.generate("prompt")
    assert error.value.status_code == status_code
    adapter.shutdown()


def test_remote_adapter_does_not_accept_http_success_for_failed_job(
    tmp_path: Path,
) -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            body = json.loads(request.content)
            return httpx.Response(202, json=job_payload(body["request_id"]))
        request_id = json.loads(requests[0].content)["request_id"]
        return sse_response(
            [
                (
                    "complete",
                    {
                        **job_payload(request_id, status="FAILED"),
                        "error_code": "INFERENCE_FAILED",
                    },
                )
            ]
        )

    requests: list[httpx.Request] = []

    def capture(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return respond(request)

    adapter = build_adapter(tmp_path, capture)
    with pytest.raises(RemoteGpuJobError, match="FAILED"):
        adapter.generate("prompt")
    adapter.shutdown()


def test_remote_adapter_surfaces_sse_error_event_without_mock_fallback(
    tmp_path: Path,
) -> None:
    requests: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.method == "POST":
            body = json.loads(request.content)
            return httpx.Response(202, json=job_payload(body["request_id"]))
        request_id = json.loads(requests[0].content)["request_id"]
        return sse_response(
            [
                (
                    "error",
                    {
                        "request_id": request_id,
                        "job_id": JOB_ID,
                        "error_code": "MODEL_NOT_FOUND",
                    },
                )
            ]
        )

    adapter = build_adapter(tmp_path, respond)
    with pytest.raises(RemoteGpuJobError, match="MODEL_NOT_FOUND"):
        adapter.generate("prompt")
    adapter.shutdown()


def test_remote_adapter_rejects_malformed_sse_and_requests_cancel(
    tmp_path: Path,
) -> None:
    cancel_calls = 0

    def respond(request: httpx.Request) -> httpx.Response:
        nonlocal cancel_calls
        if request.url.path.endswith("/cancel"):
            cancel_calls += 1
            return httpx.Response(200, json={"status": "CANCELLED"})
        if request.method == "POST":
            body = json.loads(request.content)
            return httpx.Response(202, json=job_payload(body["request_id"]))
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content="event: token\ndata: not-json\n\n",
        )

    adapter = build_adapter(tmp_path, respond)
    with pytest.raises(RemoteGpuNodeError, match="malformed event"):
        adapter.generate("prompt")
    assert cancel_calls == 1
    adapter.shutdown()


def test_remote_adapter_detects_interrupted_sse_and_requests_cancel(
    tmp_path: Path,
) -> None:
    cancel_calls = 0

    def respond(request: httpx.Request) -> httpx.Response:
        nonlocal cancel_calls
        if request.url.path.endswith("/cancel"):
            cancel_calls += 1
            return httpx.Response(200, json={"status": "CANCELLED"})
        if request.method == "POST":
            body = json.loads(request.content)
            return httpx.Response(202, json=job_payload(body["request_id"]))
        body = json.loads(requests[0].content)
        request_id = body["request_id"]
        return sse_response([("token", {"request_id": request_id, "text": "partial"})])

    requests: list[httpx.Request] = []

    def capture(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return respond(request)

    adapter = build_adapter(tmp_path, capture)
    with pytest.raises(RemoteGpuNodeError, match="before a completed event"):
        adapter.generate("prompt")
    assert cancel_calls == 1
    adapter.shutdown()


class _ReadTimeoutStream(httpx.SyncByteStream):
    def __iter__(self) -> Iterator[bytes]:
        raise httpx.ReadTimeout("simulated SSE timeout")


def test_remote_adapter_times_out_and_requests_cancel(tmp_path: Path) -> None:
    cancel_calls = 0

    def respond(request: httpx.Request) -> httpx.Response:
        nonlocal cancel_calls
        if request.url.path.endswith("/cancel"):
            cancel_calls += 1
            return httpx.Response(200, json={"status": "CANCELLED"})
        if request.method == "POST":
            body = json.loads(request.content)
            return httpx.Response(202, json=job_payload(body["request_id"]))
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            stream=_ReadTimeoutStream(),
        )

    adapter = build_adapter(tmp_path, respond)
    with pytest.raises(RemoteGpuInferenceTimeout):
        adapter.generate("prompt")
    assert cancel_calls == 1
    adapter.shutdown()


def test_remote_adapter_cancels_when_stream_consumer_closes(
    tmp_path: Path,
) -> None:
    cancel_calls = 0

    def respond(request: httpx.Request) -> httpx.Response:
        nonlocal cancel_calls
        if request.url.path.endswith("/cancel"):
            cancel_calls += 1
            return httpx.Response(200, json={"status": "CANCELLED"})
        if request.method == "POST":
            body = json.loads(request.content)
            return httpx.Response(202, json=job_payload(body["request_id"]))
        body = json.loads(requests[0].content)
        request_id = body["request_id"]
        return sse_response(
            [("token", {"request_id": request_id, "job_id": JOB_ID, "text": "part"})]
        )

    requests: list[httpx.Request] = []

    def capture(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return respond(request)

    adapter = build_adapter(tmp_path, capture)
    stream = adapter.stream_generate("prompt")
    assert next(stream) == "part"
    stream.close()
    assert cancel_calls == 1
    adapter.shutdown()


def test_remote_adapter_cancel_and_wait_for_job_use_job_sse(tmp_path: Path) -> None:
    requests: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path.endswith("/cancel"):
            return httpx.Response(200, json={"status": "CANCELLED"})
        if request.method == "POST":
            body = json.loads(request.content)
            return httpx.Response(202, json=job_payload(body["request_id"]))
        body = json.loads(requests[0].content)
        request_id = body["request_id"]
        result = "completed"
        return sse_response(
            [
                ("token", {"request_id": request_id, "job_id": JOB_ID, "text": result}),
                (
                    "complete",
                    job_payload(request_id, status="COMPLETED", response=result),
                ),
            ]
        )

    adapter = build_adapter(tmp_path, respond)
    job_id = adapter.submit("prompt")
    result = adapter.wait_for_job(job_id)
    assert result["response"] == "completed"
    assert requests[-1].url.path == f"/api/v1/jobs/{JOB_ID}/stream"
    assert adapter.cancel(JOB_ID)["status"] == "CANCELLED"
    adapter.shutdown()


def test_remote_adapter_reports_node_offline_and_http_auth_errors(
    tmp_path: Path,
) -> None:
    def offline(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("offline")

    adapter = build_adapter(tmp_path, offline)
    with pytest.raises(RemoteGpuConnectionError):
        adapter.connect()
    assert not adapter.health_check()
    adapter.shutdown()

    def unauthorized(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(401)

    adapter = build_adapter(tmp_path, unauthorized)
    with pytest.raises(RemoteGpuHttpError) as error:
        adapter.connect()
    assert error.value.status_code == 401
    adapter.shutdown()


def test_remote_config_requires_https_and_a_trusted_ca_bundle(tmp_path: Path) -> None:
    ca_bundle = tmp_path / "ca.pem"
    ca_bundle.write_text("test-only", encoding="utf-8")
    with pytest.raises(ValueError, match="base HTTPS URL"):
        RemoteGpuNodeConfig(endpoint="http://192.168.2.85:8765", ca_bundle_file=ca_bundle)
    with pytest.raises(ValueError, match="private IPv4 address"):
        RemoteGpuNodeConfig(endpoint="https://example.com:8765", ca_bundle_file=ca_bundle)
    with pytest.raises(ValueError, match="private IPv4 address"):
        RemoteGpuNodeConfig(endpoint="https://127.0.0.1:8765", ca_bundle_file=ca_bundle)
    with pytest.raises(ValueError, match="restricted to Agent TCP port 8765"):
        RemoteGpuNodeConfig(endpoint="https://192.168.2.85:11434", ca_bundle_file=ca_bundle)
    with pytest.raises(ValueError, match="trusted CA bundle"):
        RemoteGpuNodeConfig(
            endpoint="https://192.168.2.85:8765",
            ca_bundle_file=tmp_path / "missing-ca.pem",
        )
