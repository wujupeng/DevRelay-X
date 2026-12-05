"""D2 local integration: D1 API + S1 v2 completion protocol + RemoteGpuRuntimeAdapter.

A MockTransport simulates the WindowsGpuNode HTTP API (health, capabilities,
models, inference, SSE stream). No real ``.2``/``.3`` node is contacted. The test
drives the D1 control API end-to-end and asserts the adapter negotiated protocol
v2, consumed the SSE terminal frame, and enforced model consistency.
"""

import json
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any
from uuid import UUID

import httpx
import pytest
from fastapi.testclient import TestClient

from drx import api
from drx.api import app as api_app

_TOKEN = "expected-" + "x" * 40
_JOB_ID = "7f0d7f0f-68b5-4321-9c95-8dbde43d9910"


@pytest.fixture(autouse=True)
def _clear_runtime() -> Iterator[None]:
    api.reset_runtime()
    yield
    runtime = api._runtime
    shutdown = getattr(runtime, "shutdown", None)
    if callable(shutdown):
        shutdown()
    api.reset_runtime()


def _client() -> TestClient:
    return TestClient(api_app)


def _write_config(tmp_path: Path) -> Path:
    ca = tmp_path / "trusted-ca.pem"
    ca.write_text("test-only CA placeholder", encoding="utf-8")
    path = tmp_path / "runtime.yaml"
    path.write_text(
        "type: remote_gpu\n"
        "mode: remote_gpu\n"
        "endpoint: https://192.168.2.2:8765\n"
        "model: qwen2.5-coder:3b\n"
        f"ca_bundle_file: {ca}\n"
        "token_env_var: DRX_TEST_REMOTE_TOKEN\n"
        "expected_node_id: Node-002\n",
        encoding="utf-8",
    )
    return path


def _job(request_id: str, status: str, *, response: str | None = None) -> dict[str, Any]:
    completed = status == "COMPLETED"
    return {
        "request_id": request_id,
        "job_id": _JOB_ID,
        "status": status,
        "model": "qwen2.5-coder:3b",
        "response": response,
        "usage": {"prompt_tokens": 8, "completion_tokens": 2} if completed else None,
        "done": True if completed else None,
        "done_reason": "stop" if completed else None,
        "completion_status": "completed" if completed else None,
        "metrics": {
            "duration_ms": 154 if completed else None,
            "gpu_memory_used_mib": None,
            "resource_metrics_available": False,
        },
        "mock": False,
        "inference_backend": "ollama",
        "error_code": None,
        "created_at": "2026-12-01T00:00:00+00:00",
        "started_at": None if status == "QUEUED" else "2026-12-01T00:00:01+00:00",
        "completed_at": "2026-12-01T00:00:02+00:00" if completed else None,
    }


def _token_event(text: str) -> str:
    return f"event: token\ndata: {json.dumps({'text': text})}\n\n"


def _complete_event(payload: dict[str, Any]) -> str:
    return f"event: complete\ndata: {json.dumps(payload)}\n\n"


def _handler(
    models_payload: Any = None,
    *,
    models_status: int = 200,
    on_request: Callable[[httpx.Request], None] | None = None,
) -> Callable[[httpx.Request], httpx.Response]:
    state: dict[str, str] = {"request_id": ""}

    def handle(request: httpx.Request) -> httpx.Response:
        if on_request is not None:
            on_request(request)
        if request.headers.get("authorization") != f"Bearer {_TOKEN}":
            return httpx.Response(401, json={"error": "unauthorized"})
        path = request.url.path
        if request.method == "GET" and path == "/api/v1/health":
            return httpx.Response(
                200,
                json={"node_id": "Node-002", "status": "ok", "protocol_version": 2},
            )
        if request.method == "GET" and path == "/api/v1/capabilities":
            return httpx.Response(
                200,
                json={
                    "protocol_version": 2,
                    "inference_backend": "ollama",
                    "mock": False,
                    "capabilities": ["text-generation", "streaming"],
                },
            )
        if request.method == "GET" and path == "/api/v1/models":
            models = (
                models_payload
                if models_payload is not None
                else [{"id": "qwen2.5-coder:3b", "mock": False}]
            )
            return httpx.Response(models_status, json={"models": models})
        if request.method == "POST" and path == "/api/v1/inference":
            body = json.loads(request.content)
            state["request_id"] = str(UUID(body["request_id"]))
            return httpx.Response(202, json=_job(state["request_id"], "QUEUED"))
        if request.method == "GET" and path == f"/api/v1/jobs/{_JOB_ID}/stream":
            completed = _job(state["request_id"], "COMPLETED", response="hello gpu")
            stream = (
                _token_event("hello ")
                + _token_event("gpu")
                + _complete_event(completed)
            )
            return httpx.Response(
                200,
                content=stream,
                headers={"content-type": "text/event-stream"},
            )
        raise AssertionError(f"unexpected contract request: {request.method} {path}")

    return handle


def _patch_transport(
    monkeypatch: pytest.MonkeyPatch,
    handler: Callable[[httpx.Request], httpx.Response],
) -> None:
    real_client = httpx.Client

    def mock_client(**kwargs: Any) -> httpx.Client:
        return real_client(
            transport=httpx.MockTransport(handler),
            timeout=kwargs["timeout"],
            trust_env=False,
        )

    monkeypatch.setattr("drx.runtime.remote_gpu.httpx.Client", mock_client)


def test_api_generate_end_to_end_v2(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    path = _write_config(tmp_path)
    monkeypatch.setenv("DRX_API_RUNTIME_CONFIG", str(path))
    monkeypatch.setenv("DRX_TEST_REMOTE_TOKEN", _TOKEN)
    client = _client()  # build before patching httpx.Client
    paths: list[str] = []
    _patch_transport(monkeypatch, _handler(on_request=lambda req: paths.append(req.url.path)))

    response = client.post("/api/v1/generate", json={"prompt": "write a program"})

    assert response.status_code == 200
    assert response.json() == {"content": "hello gpu"}
    assert "/api/v1/models" in paths
    assert "/api/v1/capabilities" in paths
    assert "/api/v1/inference" in paths
    assert f"/api/v1/jobs/{_JOB_ID}/stream" in paths


def test_api_health_end_to_end_v2(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    path = _write_config(tmp_path)
    monkeypatch.setenv("DRX_API_RUNTIME_CONFIG", str(path))
    monkeypatch.setenv("DRX_TEST_REMOTE_TOKEN", _TOKEN)
    client = _client()
    _patch_transport(monkeypatch, _handler())

    response = client.get("/api/v1/runtime/health")

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["node"]["node_id"] == "Node-002"


def test_api_model_mismatch_real_factory(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    path = _write_config(tmp_path)
    monkeypatch.setenv("DRX_API_RUNTIME_CONFIG", str(path))
    monkeypatch.setenv("DRX_TEST_REMOTE_TOKEN", _TOKEN)
    client = _client()
    handler = _handler(models_payload=[{"id": "qwen2.5-coder:1.5b", "mock": False}])
    _patch_transport(monkeypatch, handler)

    response = client.post("/api/v1/generate", json={"prompt": "x"})

    assert response.status_code == 409
    assert "content" not in response.json()


def test_api_model_inventory_error_real_factory(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    path = _write_config(tmp_path)
    monkeypatch.setenv("DRX_API_RUNTIME_CONFIG", str(path))
    monkeypatch.setenv("DRX_TEST_REMOTE_TOKEN", _TOKEN)
    client = _client()
    handler = _handler(models_status=503, models_payload={"error": "down"})
    _patch_transport(monkeypatch, handler)

    response = client.get("/api/v1/runtime/health")

    assert response.status_code == 502
    assert response.json()["detail"] == "model consistency check failed (unavailable)"