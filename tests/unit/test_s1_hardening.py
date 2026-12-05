"""S1 hardening: F1 real-backend completion protocol, F2 version negotiation,
F4 explicit failure completion_status, F5 strict RUNNING-to-COMPLETED guard."""

import asyncio
import json
import secrets
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import httpx
import pytest
from pydantic import ValidationError

from drx.runtime.remote_gpu import (
    ProtocolVersionError,
    RemoteGpuNodeConfig,
    RemoteGpuNodeError,
    RemoteGpuRuntimeAdapter,
    UnsupportedRealBackendError,
)
from windows_gpu_node.backends import BackendCompletionError
from windows_gpu_node.config import NodeConfig
from windows_gpu_node.jobs import JobManager, JobStatus
from windows_gpu_node.models import InferenceRequest, InferenceResult

MODEL = "qwen2.5-coder:3b"
_JOB = "7f0d7f0f-68b5-4321-9c95-8dbde43d9910"
_TOKEN = secrets.token_urlsafe(32)


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def _config(tmp_path: Path, **overrides: object) -> RemoteGpuNodeConfig:
    ca = tmp_path / "ca.pem"
    ca.write_text("test-only CA placeholder", encoding="utf-8")
    values: dict[str, object] = {
        "endpoint": "https://192.168.2.2:8765",
        "ca_bundle_file": ca,
        "job_timeout_seconds": 5,
        "model_id": MODEL,
    }
    values.update(overrides)
    return RemoteGpuNodeConfig.model_validate(values)


def _job_payload(request_id: str, **overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "request_id": request_id,
        "job_id": _JOB,
        "status": "QUEUED",
        "model": MODEL,
        "response": None,
        "usage": None,
        "done": None,
        "done_reason": None,
        "completion_status": None,
        "metrics": {},
        "mock": False,
        "inference_backend": "ollama",
        "error_code": None,
        "created_at": "2026-12-01T00:00:00+00:00",
        "started_at": None,
        "completed_at": None,
    }
    payload.update(overrides)
    return payload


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


def _build_client(
    tmp_path: Path,
    *,
    protocol_version: object = 2,
    version_present: bool = True,
    submission: dict[str, object] | None = None,
    completion_overrides: dict[str, object] | None = None,
):
    config = _config(tmp_path)
    real_client = httpx.Client
    state: dict[str, object] = {"paths": [], "request_id": None}

    def respond(request: httpx.Request) -> httpx.Response:
        paths = state["paths"]
        assert isinstance(paths, list)
        paths.append(request.url.path)
        if request.url.path == "/api/v1/health":
            return httpx.Response(200, json={"status": "ok", "node_id": "Node-002"})
        if request.url.path == "/api/v1/capabilities":
            body: dict[str, object] = {}
            if version_present:
                body["protocol_version"] = protocol_version
            return httpx.Response(200, json=body)
        if request.url.path == "/api/v1/inference":
            request_id = json.loads(request.content)["request_id"]
            state["request_id"] = request_id
            if submission is not None:
                base = {**submission, "request_id": request_id}
            else:
                base = _job_payload(request_id)
            return httpx.Response(202, json=base)
        if request.url.path.endswith("/stream"):
            request_id = state["request_id"]
            assert isinstance(request_id, str)
            return httpx.Response(
                200,
                content=(
                    f"event: token\ndata: {json.dumps({'text': 'hi'})}\n\n"
                    + _complete(request_id, **(completion_overrides or {}))
                ),
                headers={"content-type": "text/event-stream"},
            )
        raise AssertionError(f"unexpected path {request.url.path}")

    def factory(**kwargs: object) -> httpx.Client:
        return real_client(
            transport=httpx.MockTransport(respond),
            timeout=kwargs["timeout"],
            trust_env=False,
        )

    with patch("drx.runtime.remote_gpu.httpx.Client", new=factory):
        adapter = RemoteGpuRuntimeAdapter(config, auth_token=_TOKEN)
    return adapter, state


# --------------------------------------------------------------------------- #
# F2: explicit protocol version negotiation
# --------------------------------------------------------------------------- #
def test_f2_version_2_connect_succeeds(tmp_path: Path) -> None:
    adapter, state = _build_client(tmp_path, protocol_version=2)
    try:
        health = adapter.connect()
        assert health["node_id"] == "Node-002"
        assert adapter._protocol_version == 2
        assert state["paths"] == ["/api/v1/health", "/api/v1/capabilities"]
    finally:
        adapter.shutdown()


@pytest.mark.parametrize(
    ("protocol_version", "version_present", "match"),
    [
        (1, True, "older than the required"),
        (None, False, "did not report protocol_version"),
        ("two", True, "non-numeric"),
        (3, True, "newer than the supported"),
    ],
)
def test_f2_incompatible_version_rejected(
    tmp_path: Path, protocol_version: object, version_present: bool, match: str
) -> None:
    adapter, _ = _build_client(
        tmp_path, protocol_version=protocol_version, version_present=version_present
    )
    try:
        with pytest.raises(ProtocolVersionError, match=match):
            adapter.connect()
    finally:
        adapter.shutdown()


def test_f2_version_mismatch_submits_no_real_inference(tmp_path: Path) -> None:
    adapter, state = _build_client(tmp_path, protocol_version=1)
    try:
        with pytest.raises(ProtocolVersionError):
            adapter.generate("synthetic")
        paths = state["paths"]
        assert isinstance(paths, list)
        assert "/api/v1/inference" not in paths
    finally:
        adapter.shutdown()


# --------------------------------------------------------------------------- #
# F1: real backend whitelist / fail-closed, mock boundary
# --------------------------------------------------------------------------- #
def test_f1_real_ollama_missing_done_reason_fails(tmp_path: Path) -> None:
    adapter, _ = _build_client(
        tmp_path, completion_overrides={"done_reason": None}
    )
    try:
        with pytest.raises(RemoteGpuNodeError, match="missing done_reason"):
            adapter.generate("x")
    finally:
        adapter.shutdown()


def test_f1_future_real_backend_fails_closed(tmp_path: Path) -> None:
    submission = _job_payload("placeholder", inference_backend="future_backend")
    adapter, _ = _build_client(
        tmp_path,
        submission=submission,
        completion_overrides={
            "inference_backend": "future_backend",
            "done_reason": None,
        },
    )
    try:
        with pytest.raises(UnsupportedRealBackendError):
            adapter.generate("x")
    finally:
        adapter.shutdown()


def test_f1_unknown_real_backend_fails_closed(tmp_path: Path) -> None:
    submission = _job_payload("placeholder", inference_backend="mystery_backend")
    adapter, _ = _build_client(
        tmp_path,
        submission=submission,
        completion_overrides={"inference_backend": "mystery_backend"},
    )
    try:
        with pytest.raises(UnsupportedRealBackendError):
            adapter.generate("x")
    finally:
        adapter.shutdown()


def test_f1_mock_terminal_frame_accepted(tmp_path: Path) -> None:
    submission = _job_payload("placeholder", mock=True, inference_backend="mock")
    adapter, _ = _build_client(
        tmp_path,
        submission=submission,
        completion_overrides={
            "mock": True,
            "inference_backend": "mock",
            "done_reason": None,
        },
    )
    try:
        assert adapter.generate("x") == "hi"
        assert adapter.last_execution_metadata["mock"] is True
    finally:
        adapter.shutdown()


def test_f1_request_cannot_forge_mock_or_backend() -> None:
    with pytest.raises(ValidationError):
        InferenceRequest(
            request_id=uuid4(),
            model=MODEL,
            prompt="x",
            mock=True,  # type: ignore[call-arg]
        )
    with pytest.raises(ValidationError):
        InferenceRequest(
            request_id=uuid4(),
            model=MODEL,
            prompt="x",
            inference_backend="mock",  # type: ignore[call-arg]
        )


# --------------------------------------------------------------------------- #
# F4 / F5: server Job terminal states and strict RUNNING guard
# --------------------------------------------------------------------------- #
def _request(timeout_seconds: int = 5) -> InferenceRequest:
    return InferenceRequest(
        request_id=uuid4(),
        model=MODEL,
        prompt="job hardening",
        max_tokens=8,
        timeout_seconds=timeout_seconds,
    )


class _RaisingRuntime:
    name = "ollama"
    mock = False

    async def generate(self, request: InferenceRequest) -> InferenceResult:
        raise BackendCompletionError("truncated", classification="done_reason_length")


class _IncompleteRuntime:
    name = "ollama"
    mock = False

    async def generate(self, request: InferenceRequest) -> InferenceResult:
        return InferenceResult(
            response="partial",
            usage=None,
            mock=False,
            inference_backend="ollama",
            done=False,
            done_reason=None,
            completion_status="incomplete",
        )


class _SlowRuntime:
    name = "ollama"
    mock = False

    def __init__(self, *, delay: float, suppress_cancel: bool = False) -> None:
        self.delay = delay
        self.suppress_cancel = suppress_cancel

    async def generate(self, request: InferenceRequest) -> InferenceResult:
        try:
            await asyncio.sleep(self.delay)
        except asyncio.CancelledError:
            if not self.suppress_cancel:
                raise
        return InferenceResult(
            response="ok",
            usage=None,
            mock=False,
            inference_backend="ollama",
            done=True,
            done_reason="stop",
            completion_status="completed",
        )


async def _wait_status(job, states: set[JobStatus], attempts: int = 300) -> None:
    for _ in range(attempts):
        if job.status in states:
            return
        await asyncio.sleep(0.01)
    raise AssertionError(f"job stuck at {job.status}")


def _run_job(
    runtime, *, max_job_timeout: int = 300, action
) -> object:
    config = NodeConfig(max_job_timeout_seconds=max_job_timeout)

    async def run() -> object:
        manager = JobManager(config, runtime)
        await manager.start()
        try:
            return await action(manager)
        finally:
            await manager.stop()

    return asyncio.run(run())


def test_f4_failed_job_has_explicit_completion_status() -> None:
    async def action(manager: JobManager) -> object:
        job, _ = manager.submit(_request())
        await _wait_status(job, {JobStatus.FAILED})
        return job

    job = _run_job(_RaisingRuntime(), action=action)
    assert job.status == JobStatus.FAILED
    assert job.error_code == "done_reason_length"
    assert job.completion_status == "failed"


def test_f4_incomplete_completion_status() -> None:
    async def action(manager: JobManager) -> object:
        job, _ = manager.submit(_request())
        await _wait_status(job, {JobStatus.FAILED})
        return job

    job = _run_job(_IncompleteRuntime(), action=action)
    assert job.status == JobStatus.FAILED
    assert job.error_code == "INCOMPLETE_COMPLETION"
    assert job.completion_status == "incomplete"


def test_f4_timeout_completion_status() -> None:
    async def action(manager: JobManager) -> object:
        job, _ = manager.submit(_request(timeout_seconds=1))
        await _wait_status(job, {JobStatus.TIMEOUT})
        return job

    job = _run_job(_SlowRuntime(delay=2), max_job_timeout=300, action=action)
    assert job.status == JobStatus.TIMEOUT
    assert job.completion_status == "timeout"


def test_f4_cancelled_completion_status() -> None:
    async def action(manager: JobManager) -> object:
        job, _ = manager.submit(_request(timeout_seconds=5))
        await _wait_status(job, {JobStatus.RUNNING})
        manager.cancel(job.job_id)
        await _wait_status(job, {JobStatus.CANCELLED})
        return job

    job = _run_job(_SlowRuntime(delay=2), action=action)
    assert job.status == JobStatus.CANCELLED
    assert job.completion_status == "cancelled"


def test_f5_cancel_racing_completion_never_promotes_to_completed() -> None:
    async def action(manager: JobManager) -> object:
        job, _ = manager.submit(_request(timeout_seconds=5))
        await _wait_status(job, {JobStatus.RUNNING})
        manager.cancel(job.job_id)
        # The suppressed inner task returns done=True after cancellation; the
        # terminal guard must keep CANCELLED.
        await asyncio.sleep(0.05)
        return job

    job = _run_job(_SlowRuntime(delay=0.2, suppress_cancel=True), action=action)
    assert job.status == JobStatus.CANCELLED
    assert job.completion_status == "cancelled"


def test_f5_timeout_racing_completion_never_promotes_to_completed() -> None:
    async def action(manager: JobManager) -> object:
        job, _ = manager.submit(_request(timeout_seconds=1))
        await _wait_status(job, {JobStatus.TIMEOUT}, attempts=400)
        return job

    job = _run_job(
        _SlowRuntime(delay=1.2, suppress_cancel=True),
        max_job_timeout=300,
        action=action,
    )
    assert job.status == JobStatus.TIMEOUT
    assert job.completion_status == "timeout"