import json
from pathlib import Path
from typing import Any
from unittest.mock import patch

import httpx

from drx.runtime.fixture import FixtureRuntime
from drx.runtime.interface import ModelRuntime
from drx.runtime.remote_gpu import RemoteGpuNodeConfig, RemoteGpuRuntimeAdapter

_MODEL = "contract-fixture-model"
_JOB_ID = "7f0d7f0f-68b5-4321-9c95-8dbde43d9910"
_TOKEN = "fixture-contract-token-not-a-credential"
_RESPONSE = "deterministic runtime response"


def _assert_runtime_contract(runtime: ModelRuntime) -> None:
    assert runtime.health_check()
    assert runtime.capabilities()
    models = runtime.list_models()
    assert any(model.get("id") == _MODEL for model in models)
    metrics = runtime.metrics()
    assert metrics.mock is True
    assert metrics.inference_backend in {"fixture", "ollama"}
    assert runtime.generate("contract prompt") == _RESPONSE
    assert isinstance(runtime.cancel(), bool)


def test_fixture_runtime_satisfies_model_runtime_contract() -> None:
    runtime = FixtureRuntime([_RESPONSE], model_id=_MODEL)
    try:
        _assert_runtime_contract(runtime)
        assert runtime.identify()["type"] == "fixture"
        assert runtime.identify()["mock"] is True
        assert "RTX" not in str(runtime.metrics().gpu_devices)
    finally:
        runtime.shutdown()


def test_remote_gpu_adapter_satisfies_same_mocked_runtime_contract(
    tmp_path: Path,
) -> None:
    ca_bundle = tmp_path / "ca.pem"
    ca_bundle.write_text("test-only CA placeholder", encoding="utf-8")
    config = RemoteGpuNodeConfig(
        endpoint="https://10.10.0.2:8765",
        ca_bundle_file=ca_bundle,
        expected_node_id="contract-node",
        model_id=_MODEL,
        job_timeout_seconds=2,
    )
    request_ids: list[str] = []
    original_httpx_client = httpx.Client

    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/health":
            return httpx.Response(
                200,
                json={"status": "ok", "node_id": "contract-node"},
            )
        if request.url.path == "/api/v1/capabilities":
            return httpx.Response(
                200,
                json={
                    "capabilities": ["text-generation", "streaming"],
                    "mock": True,
                    "inference_backend": "fixture",
                    "max_concurrent_jobs": 1,
                },
            )
        if request.url.path == "/api/v1/models":
            return httpx.Response(
                200,
                json={"models": [{"id": _MODEL, "mock": True}]},
            )
        if request.url.path == "/api/v1/metrics":
            return httpx.Response(
                200,
                json={"active_jobs": 0, "hardware": {}},
            )
        if request.method == "POST" and request.url.path == "/api/v1/inference":
            body = json.loads(request.content)
            return httpx.Response(
                202,
                json={
                    "request_id": body["request_id"],
                    "job_id": _JOB_ID,
                    "status": "QUEUED",
                    "model": _MODEL,
                    "response": None,
                    "usage": None,
                    "metrics": {},
                    "mock": True,
                    "inference_backend": "fixture",
                },
            )
        if request.url.path == f"/api/v1/jobs/{_JOB_ID}/stream":
            complete = {
                "request_id": request_ids[-1],
                "job_id": _JOB_ID,
                "status": "COMPLETED",
                "model": _MODEL,
                "response": _RESPONSE,
                "usage": None,
                "done": True,
                "done_reason": None,
                "completion_status": "completed",
                "metrics": {},
                "mock": True,
                "inference_backend": "fixture",
            }
            stream = (
                f"event: token\ndata: {json.dumps({'text': _RESPONSE})}\n\n"
                f"event: complete\ndata: {json.dumps(complete)}\n\n"
            )
            return httpx.Response(
                200,
                content=stream,
                headers={"content-type": "text/event-stream"},
            )
        raise AssertionError(f"unexpected contract request: {request.method} {request.url}")

    original_respond = respond

    def tracking_respond(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path == "/api/v1/inference":
            request_ids.append(json.loads(request.content)["request_id"])
        return original_respond(request)

    def client_factory(**kwargs: Any) -> httpx.Client:
        return original_httpx_client(
            transport=httpx.MockTransport(tracking_respond),
            **kwargs,
        )

    with patch("drx.runtime.remote_gpu.httpx.Client", new=client_factory):
        runtime = RemoteGpuRuntimeAdapter(config, auth_token=_TOKEN)
    runtime._protocol_version = 2
    try:
        _assert_runtime_contract(runtime)
        assert runtime.identify()["type"] == "remote_gpu"
        assert runtime.last_execution_metadata["mock"] is True
    finally:
        runtime.shutdown()
