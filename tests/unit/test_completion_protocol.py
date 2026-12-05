import asyncio
import json
import secrets
from pathlib import Path
from unittest.mock import patch
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from starlette.types import ASGIApp, Receive, Scope, Send

from drx.runtime.remote_gpu import (
    RemoteGpuJobError,
    RemoteGpuNodeConfig,
    RemoteGpuNodeError,
    RemoteGpuRuntimeAdapter,
)
from windows_gpu_node.app import create_app
from windows_gpu_node.backends import (
    OLLAMA_BASE_URL,
    BackendCompletionError,
    BackendProtocolError,
    RealOllamaBackend,
)
from windows_gpu_node.config import NodeConfig
from windows_gpu_node.jobs import MockRuntime
from windows_gpu_node.models import InferenceRequest

MODEL = "qwen2.5-coder:3b"
_JOB_ID = "7f0d7f0f-68b5-4321-9c95-8dbde43d9910"
_TOKEN = secrets.token_urlsafe(32)


# --------------------------------------------------------------------------- #
# Server-side Ollama completion protocol
# --------------------------------------------------------------------------- #
def _request() -> InferenceRequest:
    return InferenceRequest(
        request_id=uuid4(),
        model=MODEL,
        prompt="completion protocol",
        max_tokens=16,
        timeout_seconds=5,
    )


def _backend(handler) -> RealOllamaBackend:
    client = httpx.AsyncClient(
        base_url=OLLAMA_BASE_URL,
        transport=httpx.MockTransport(handler),
        trust_env=False,
    )
    return RealOllamaBackend(model_id=MODEL, client=client)


def _frames(*payloads: dict) -> str:
    return "".join(json.dumps(payload) + "\n" for payload in payloads)


def test_stream_natural_stop_propagates_done_reason() -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": MODEL}]})
        return httpx.Response(
            200,
            content=_frames(
                {"response": "A", "done": False},
                {
                    "response": "B",
                    "done": True,
                    "done_reason": "stop",
                    "prompt_eval_count": 6,
                    "eval_count": 2,
                },
            ),
        )

    async def run() -> None:
        backend = _backend(respond)
        events = [event async for event in backend.stream_generate(_request())]
        assert [event.delta for event in events if event.type == "token"] == ["A", "B"]
        completion = events[-1]
        assert completion.type == "completed"
        assert completion.done is True
        assert completion.done_reason == "stop"
        assert completion.completion_status == "completed"
        await backend.close()

    asyncio.run(run())


@pytest.mark.parametrize(
    ("final_frame", "classification"),
    [
        ({"done": True, "done_reason": "length"}, "done_reason_length"),
        ({"done": True}, "done_reason_missing"),
        ({"done": True, "done_reason": "eos"}, "done_reason_unknown"),
    ],
)
def test_stream_rejects_non_success_terminal_frame(
    final_frame: dict, classification: str
) -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": MODEL}]})
        return httpx.Response(
            200,
            content=_frames({"response": "partial", "done": False}, final_frame),
        )

    async def run() -> None:
        backend = _backend(respond)
        with pytest.raises(BackendCompletionError) as error:
            _ = [event async for event in backend.stream_generate(_request())]
        assert error.value.error_classification == classification
        await backend.close()

    asyncio.run(run())


def test_stream_without_done_frame_is_incomplete_even_with_partial_text() -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": MODEL}]})
        return httpx.Response(200, content=_frames({"response": "partial", "done": False}))

    async def run() -> None:
        backend = _backend(respond)
        with pytest.raises(BackendCompletionError) as error:
            _ = [event async for event in backend.stream_generate(_request())]
        assert error.value.error_classification == "incomplete_stream"
        await backend.close()

    asyncio.run(run())


def test_stream_malformed_ndjson_fails_closed() -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": MODEL}]})
        return httpx.Response(200, content="{not-json}\n")

    async def run() -> None:
        backend = _backend(respond)
        with pytest.raises(BackendProtocolError):
            _ = [event async for event in backend.stream_generate(_request())]
        await backend.close()

    asyncio.run(run())


def test_non_stream_generate_validates_done_reason() -> None:
    def good(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": MODEL}]})
        return httpx.Response(
            200,
            json={
                "response": "ok",
                "done": True,
                "done_reason": "stop",
                "prompt_eval_count": 3,
                "eval_count": 1,
            },
        )

    def truncated(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": MODEL}]})
        return httpx.Response(
            200,
            json={"response": "partial", "done": True, "done_reason": "length"},
        )

    async def run() -> None:
        backend = _backend(good)
        result = await backend.generate(_request())
        assert result.done is True
        assert result.done_reason == "stop"
        await backend.close()

        backend = _backend(truncated)
        with pytest.raises(BackendCompletionError) as error:
            await backend.generate(_request())
        assert error.value.error_classification == "done_reason_length"
        await backend.close()

    asyncio.run(run())


# --------------------------------------------------------------------------- #
# Server job path + SSE complete
# --------------------------------------------------------------------------- #
class _SourceOverride:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            scope = {**scope, "client": ("127.0.0.1", 12345)}
        await self.app(scope, receive, send)


def _hardware() -> dict[str, object]:
    return {"nvidia": {"nvidia_smi_available": False, "devices": []}}


def _headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {_TOKEN}"}


def _body(model: str) -> dict[str, object]:
    return {
        "request_id": str(uuid4()),
        "model": model,
        "prompt": "protocol job",
        "max_tokens": 8,
        "temperature": 0.0,
        "timeout_seconds": 5,
    }


class _TruncatingBackend:
    name = "ollama"
    mock = False

    async def health(self) -> bool:
        return True

    async def capabilities(self) -> dict[str, object]:
        return {"inference_backend": "ollama", "mock": False}

    async def list_models(self) -> list[dict[str, object]]:
        return [{"id": MODEL, "backend": "ollama", "mock": False}]

    async def generate(self, _request: InferenceRequest):
        raise BackendCompletionError("truncated", classification="done_reason_length")

    def stream_generate(self, _request: InferenceRequest):  # pragma: no cover
        raise BackendCompletionError("truncated", classification="done_reason_length")

    async def cancel(self, _request_id: UUID) -> bool:
        return False

    async def close(self) -> None:
        return None


def _wait_job(client: TestClient, job_id: str, expected: set[str]) -> dict:
    for _ in range(200):
        response = client.get(f"/api/v1/jobs/{job_id}", headers=_headers())
        assert response.status_code == 200
        job = response.json()
        if job["status"] in expected:
            return job
        asyncio.run(asyncio.sleep(0.01))
    raise AssertionError(f"job {job_id} never reached {expected}")


def test_job_stream_emits_single_complete_with_done_reason() -> None:
    app = create_app(
        NodeConfig(),
        auth_token=_TOKEN,
        hardware_probe=_hardware,
        runtime=MockRuntime(model_id="mock-only-v1"),
    )
    client = TestClient(_SourceOverride(app))
    with client:
        submitted = client.post(
            "/api/v1/inference", json=_body("mock-only-v1"), headers=_headers()
        )
        assert submitted.status_code == 202
        job = _wait_job(client, submitted.json()["job_id"], {"COMPLETED"})
        assert job["done"] is True
        assert job["completion_status"] == "completed"
        stream = client.get(
            f"/api/v1/jobs/{job['job_id']}/stream", headers=_headers()
        )
    assert stream.headers["content-type"].startswith("text/event-stream")
    assert stream.text.count("event: complete") == 1
    assert '"done": true' in stream.text


def test_truncated_job_is_failed_and_stream_complete_is_not_success() -> None:
    app = create_app(
        NodeConfig(),
        auth_token=_TOKEN,
        hardware_probe=_hardware,
        runtime=_TruncatingBackend(),
    )
    client = TestClient(_SourceOverride(app))
    with client:
        submitted = client.post(
            "/api/v1/inference", json=_body(MODEL), headers=_headers()
        )
        assert submitted.status_code == 202
        job = _wait_job(client, submitted.json()["job_id"], {"FAILED"})
        assert job["status"] == "FAILED"
        assert job["error_code"] == "done_reason_length"
        stream = client.get(
            f"/api/v1/jobs/{job['job_id']}/stream", headers=_headers()
        )
    assert "event: complete" in stream.text
    assert '"status": "FAILED"' in stream.text
    assert '"status": "COMPLETED"' not in stream.text


# --------------------------------------------------------------------------- #
# Client adapter completion validation
# --------------------------------------------------------------------------- #
def _adapter_config(tmp_path: Path) -> RemoteGpuNodeConfig:
    ca = tmp_path / "trusted-ca.pem"
    ca.write_text("test-only CA placeholder", encoding="utf-8")
    return RemoteGpuNodeConfig(
        endpoint="https://192.168.2.2:8765",
        ca_bundle_file=ca,
        job_timeout_seconds=2,
        model_id=MODEL,
    )


def _job_payload(request_id: str, **overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "request_id": request_id,
        "job_id": _JOB_ID,
        "status": "QUEUED",
        "model": MODEL,
        "response": None,
        "usage": None,
        "done": None,
        "done_reason": None,
        "completion_status": None,
        "metrics": {"duration_ms": 1},
        "mock": False,
        "inference_backend": "ollama",
        "error_code": None,
        "created_at": "2026-12-01T00:00:00+00:00",
        "started_at": "2026-12-01T00:00:01+00:00",
        "completed_at": None,
    }
    payload.update(overrides)
    return payload


def _build_adapter(tmp_path: Path, handler) -> RemoteGpuRuntimeAdapter:
    config = _adapter_config(tmp_path)
    real_client = httpx.Client

    def factory(**kwargs: object) -> httpx.Client:
        return real_client(
            transport=httpx.MockTransport(handler),
            timeout=kwargs["timeout"],
            trust_env=False,
        )

    with patch("drx.runtime.remote_gpu.httpx.Client", new=factory):
        adapter = RemoteGpuRuntimeAdapter(config, auth_token=secrets.token_urlsafe(32))
    adapter._protocol_version = 2
    return adapter


def _stream_handler(complete: dict) -> object:
    request_ids: list[str] = []

    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/inference":
            request_id = json.loads(request.content)["request_id"]
            request_ids.append(request_id)
            return httpx.Response(202, json=_job_payload(request_id))
        if request.url.path.endswith("/stream"):
            stream = (
                f"event: token\ndata: {json.dumps({'text': 'hi'})}\n\n"
                + complete(request_ids[-1])
            )
            return httpx.Response(
                200, content=stream, headers={"content-type": "text/event-stream"}
            )
        raise AssertionError(f"unexpected path {request.url.path}")

    return respond


def _complete(request_id: str, **overrides: object) -> str:
    payload = _job_payload(
        request_id,
        status="COMPLETED",
        response="hi",
        usage={"prompt_tokens": 2, "completion_tokens": 1},
        done=True,
        done_reason="stop",
        completion_status="completed",
    )
    payload.update(overrides)
    return f"event: complete\ndata: {json.dumps(payload)}\n\n"


def test_client_accepts_natural_stop_and_records_done_reason(tmp_path: Path) -> None:
    adapter = _build_adapter(
        tmp_path, _stream_handler(lambda rid: _complete(rid))
    )
    try:
        assert adapter.generate("x") == "hi"
        assert adapter.last_execution_metadata["done_reason"] == "stop"
    finally:
        adapter.shutdown()


@pytest.mark.parametrize(
    ("overrides", "match"),
    [
        ({"done_reason": "length"}, "unsupported done_reason"),
        ({"done_reason": None}, "missing done_reason"),
        ({"done": None}, "done=true"),
    ],
)
def test_client_rejects_invalid_completion(
    tmp_path: Path, overrides: dict, match: str
) -> None:
    adapter = _build_adapter(
        tmp_path, _stream_handler(lambda rid: _complete(rid, **overrides))
    )
    try:
        with pytest.raises((RemoteGpuNodeError, RemoteGpuJobError), match=match):
            adapter.generate("x")
        assert adapter.last_execution_metadata["completion_status"] == "error"
    finally:
        adapter.shutdown()


def test_client_rejects_duplicate_and_trailing_terminal_events(tmp_path: Path) -> None:
    duplicate = _stream_handler(
        lambda rid: _complete(rid) + _complete(rid)
    )
    adapter = _build_adapter(tmp_path, duplicate)
    try:
        with pytest.raises(RemoteGpuNodeError, match="duplicate terminal"):
            adapter.generate("x")
    finally:
        adapter.shutdown()


    # Build a handler that submits first, then streams complete + trailing token.
    request_ids: list[str] = []

    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/inference":
            request_id = json.loads(request.content)["request_id"]
            request_ids.append(request_id)
            return httpx.Response(202, json=_job_payload(request_id))
        if request.url.path.endswith("/stream"):
            body = (
                f"event: token\ndata: {json.dumps({'text': 'hi'})}\n\n"
                + _complete(request_ids[-1])
                + f"event: token\ndata: {json.dumps({'text': 'late'})}\n\n"
            )
            return httpx.Response(
                200, content=body, headers={"content-type": "text/event-stream"}
            )
        raise AssertionError(request.url.path)

    adapter = _build_adapter(tmp_path, respond)
    try:
        with pytest.raises(RemoteGpuNodeError, match="after the terminal event"):
            adapter.generate("x")
    finally:
        adapter.shutdown()