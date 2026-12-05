import asyncio
import hmac
import json
import logging
import os
import time
from collections import deque
from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from fastapi import FastAPI, HTTPException
from fastapi.responses import StreamingResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from windows_gpu_node import __version__
from windows_gpu_node.backends import (
    BackendError,
    InferenceBackend,
    create_backend,
)
from windows_gpu_node.config import NodeConfig
from windows_gpu_node.hardware import discover_capabilities
from windows_gpu_node.jobs import JobManager, JobStatus
from windows_gpu_node.models import PROTOCOL_VERSION, InferenceRequest

HardwareProbe = Callable[[], dict[str, Any]]
LOGGER = logging.getLogger("windows_gpu_node")


class _RequestBodyTooLarge(Exception):
    pass


async def _json_error(send: Send, status_code: int, detail: str) -> None:
    body = ('{"detail":"' + detail + '"}').encode("utf-8")
    await send(
        {
            "type": "http.response.start",
            "status": status_code,
            "headers": [(b"content-type", b"application/json")],
        }
    )
    await send({"type": "http.response.body", "body": body})


class RequestSizeLimitMiddleware:
    def __init__(self, app: ASGIApp, *, maximum_bytes: int) -> None:
        self.app = app
        self.maximum_bytes = maximum_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers = dict(scope.get("headers", []))
        content_length = headers.get(b"content-length")
        if content_length is not None:
            try:
                declared_length = int(content_length)
            except ValueError:
                await _json_error(send, 400, "Invalid Content-Length")
                return
            if declared_length < 0 or declared_length > self.maximum_bytes:
                await _json_error(send, 413, "Request body too large")
                return

        received_bytes = 0
        response_started = False

        async def limited_receive() -> Message:
            nonlocal received_bytes
            message = await receive()
            if message["type"] == "http.request":
                received_bytes += len(message.get("body", b""))
                if received_bytes > self.maximum_bytes:
                    raise _RequestBodyTooLarge
            return message

        async def tracked_send(message: Message) -> None:
            nonlocal response_started
            if message["type"] == "http.response.start":
                response_started = True
            await send(message)

        try:
            await self.app(scope, limited_receive, tracked_send)
        except _RequestBodyTooLarge:
            if not response_started:
                await _json_error(send, 413, "Request body too large")


class BearerAndSourceMiddleware:
    def __init__(
        self,
        app: ASGIApp,
        *,
        config: NodeConfig,
        token: str,
    ) -> None:
        self.app = app
        self.config = config
        self.token = token
        self._request_times: dict[str, deque[float]] = {}

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        client = scope.get("client")
        source_address = client[0] if client else None
        if source_address is None or not self.config.permits_source(source_address):
            await _json_error(send, 403, "Source address is not allowed")
            return

        now = time.monotonic()
        request_times = self._request_times.setdefault(source_address, deque())
        cutoff = now - self.config.rate_limit_window_seconds
        while request_times and request_times[0] <= cutoff:
            request_times.popleft()
        if len(request_times) >= self.config.rate_limit_requests:
            await _json_error(send, 429, "Request rate limit exceeded")
            return
        request_times.append(now)

        headers = dict(scope.get("headers", []))
        raw_authorization = headers.get(b"authorization", b"")
        try:
            authorization = raw_authorization.decode("ascii")
        except UnicodeDecodeError:
            authorization = ""
        scheme, separator, supplied_token = authorization.partition(" ")
        if (
            not separator
            or scheme.lower() != "bearer"
            or not hmac.compare_digest(supplied_token, self.token)
        ):
            await _json_error(send, 401, "Bearer token required")
            return

        await self.app(scope, receive, send)


def create_app(
    config: NodeConfig,
    *,
    auth_token: str,
    hardware_probe: HardwareProbe = discover_capabilities,
    runtime: InferenceBackend | None = None,
) -> FastAPI:
    if len(auth_token) < 32:
        raise ValueError("Bearer token must contain at least 32 characters")

    backend = runtime or create_backend(config)
    jobs = JobManager(config, backend)
    build_commit_sha = os.environ.get("DRX_GPU_NODE_COMMIT_SHA", "unknown")
    started_at: datetime | None = None
    capabilities: dict[str, Any] = {}

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncGenerator[None, None]:
        nonlocal started_at
        started_at = datetime.now(UTC)
        capabilities.update(hardware_probe())
        await jobs.start()
        LOGGER.info(
            "Agent started node_id=%s backend=%s mock=%s",
            config.node_id,
            backend.name,
            backend.mock,
        )
        try:
            yield
        finally:
            LOGGER.info("Agent stopping node_id=%s", config.node_id)
            await jobs.stop()
            await backend.close()

    app = FastAPI(
        title="Windows GPU Node",
        version=__version__,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )
    app.state.jobs = jobs
    app.state.config = config
    app.state.runtime = backend
    app.add_middleware(
        RequestSizeLimitMiddleware,
        maximum_bytes=config.max_request_bytes,
    )
    app.add_middleware(
        BearerAndSourceMiddleware,
        config=config,
        token=auth_token,
    )

    @app.get("/api/v1/health")
    async def health() -> dict[str, object]:
        healthy = await backend.health()
        return {
            "status": "ok" if healthy else "unavailable",
            "protocol_version": PROTOCOL_VERSION,
            "node_id": config.node_id,
            "agent_version": __version__,
            "agent_commit_sha": build_commit_sha,
            "state": jobs.state,
            "mock": backend.mock,
            "inference_backend": backend.name,
            "started_at": started_at.isoformat() if started_at else None,
        }

    @app.get("/api/v1/capabilities")
    async def get_capabilities() -> dict[str, object]:
        return {
            "protocol_version": PROTOCOL_VERSION,
            "node_id": config.node_id,
            "agent_version": __version__,
            "agent_commit_sha": build_commit_sha,
            "mock": backend.mock,
            "inference_backend": backend.name,
            "max_concurrent_jobs": 1,
            **(await backend.capabilities()),
            "hardware": capabilities,
        }

    @app.get("/api/v1/metrics")
    async def get_metrics() -> dict[str, object]:
        current_hardware = hardware_probe()
        nvidia = current_hardware.get("nvidia", {})
        devices = nvidia.get("devices", []) if isinstance(nvidia, dict) else []
        gpu_metrics_available = bool(nvidia.get("nvidia_smi_available") and devices)
        active_jobs = sum(
            1 for job in jobs.jobs.values() if job.status.value == "RUNNING"
        )
        return {
            "node_id": config.node_id,
            "state": jobs.state,
            "uptime_seconds": (
                max(0, int((datetime.now(UTC) - started_at).total_seconds()))
                if started_at
                else 0
            ),
            "queue_depth": jobs.queue_depth,
            "active_jobs": active_jobs,
            "hardware": current_hardware,
            "gpu_metrics_available": gpu_metrics_available,
        }

    @app.get("/api/v1/models")
    async def list_models() -> dict[str, object]:
        try:
            models = await backend.list_models()
        except BackendError as error:
            raise HTTPException(status_code=503, detail=error.error_classification) from error
        return {"models": models}

    @app.post("/api/v1/inference/stream")
    async def stream_inference(inference_request: InferenceRequest) -> StreamingResponse:
        if jobs.draining:
            raise HTTPException(status_code=503, detail="Node is draining")
        configured_model = (
            config.mock_model_id if backend.mock else config.ollama_model_id
        )
        if inference_request.model != configured_model:
            raise HTTPException(status_code=404, detail="Model not found")
        if len(inference_request.prompt) > config.max_prompt_chars:
            raise HTTPException(status_code=413, detail="Prompt is too large")
        if (
            inference_request.system_prompt is not None
            and len(inference_request.system_prompt) > config.max_system_prompt_chars
        ):
            raise HTTPException(status_code=413, detail="System prompt is too large")

        async def event_stream() -> AsyncGenerator[str, None]:
            started = datetime.now(UTC)
            completed = False

            def sse(event: str, payload: dict[str, Any]) -> str:
                data = json.dumps(payload, ensure_ascii=True, separators=(",", ":"))
                return f"event: {event}\ndata: {data}\n\n"

            yield sse(
                "started",
                {
                    "request_id": str(inference_request.request_id),
                    "node_id": config.node_id,
                    "model": inference_request.model,
                    "mock": backend.mock,
                    "inference_backend": backend.name,
                    "transport": "https",
                    "stream": "sse",
                    "protocol_version": PROTOCOL_VERSION,
                    "started_at": started.isoformat(),
                },
            )
            try:
                async for item in backend.stream_generate(inference_request):
                    if item.type == "token":
                        yield sse(
                            "token",
                            {
                                "request_id": str(inference_request.request_id),
                                "delta": item.delta,
                            },
                        )
                    elif item.type == "completed":
                        completed = True
                        payload: dict[str, Any] = {
                            "request_id": str(inference_request.request_id),
                            "status": "completed",
                            "done": item.done,
                            "done_reason": item.done_reason,
                            "completion_status": item.completion_status,
                            "protocol_version": PROTOCOL_VERSION,
                            "mock": backend.mock,
                            "inference_backend": backend.name,
                            "started_at": started.isoformat(),
                            "ended_at": datetime.now(UTC).isoformat(),
                        }
                        if not backend.mock and item.usage is not None:
                            payload["usage"] = item.usage
                        yield sse("completed", payload)
                if not completed:
                    yield sse(
                        "error",
                        {
                            "request_id": str(inference_request.request_id),
                            "error_classification": "stream_interrupted",
                        },
                    )
            except asyncio.CancelledError:
                await backend.cancel(inference_request.request_id)
                raise
            except Exception as error:
                classification = getattr(
                    error,
                    "error_classification",
                    type(error).__name__,
                )
                yield sse(
                    "error",
                    {
                        "request_id": str(inference_request.request_id),
                        "error_classification": str(classification),
                        "mock": backend.mock,
                        "inference_backend": backend.name,
                    },
                )

        return StreamingResponse(
            event_stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.post("/api/v1/inference", status_code=202)
    async def submit_inference(
        inference_request: InferenceRequest,
    ) -> dict[str, object]:
        if jobs.draining:
            raise HTTPException(status_code=503, detail="Node is draining")
        if len(inference_request.prompt) > config.max_prompt_chars:
            raise HTTPException(status_code=413, detail="Prompt is too large")
        if (
            inference_request.system_prompt is not None
            and len(inference_request.system_prompt) > config.max_system_prompt_chars
        ):
            raise HTTPException(status_code=413, detail="System prompt is too large")

        try:
            models = await backend.list_models()
        except BackendError as error:
            raise HTTPException(status_code=503, detail=error.error_classification) from error
        configured_model = (
            config.mock_model_id if backend.mock else config.ollama_model_id
        )
        if inference_request.model != configured_model or not any(
            model.get("id") == inference_request.model for model in models
        ):
            raise HTTPException(status_code=404, detail="Model not found")

        try:
            job, _ = jobs.submit(inference_request)
        except OverflowError as error:
            raise HTTPException(status_code=429, detail="Inference queue is full") from error
        except ValueError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        return job.to_dict()

    @app.post("/api/v1/inference/{request_id}/cancel")
    async def cancel_stream(request_id: str) -> dict[str, object]:
        try:
            parsed_id = UUID(request_id)
        except ValueError as error:
            raise HTTPException(status_code=404, detail="Inference request not found") from error
        return {
            "request_id": request_id,
            "cancelled": await backend.cancel(parsed_id),
        }

    @app.get("/api/v1/jobs/{job_id}/stream")
    async def stream_job(job_id: str) -> StreamingResponse:
        try:
            parsed_id = UUID(job_id)
        except ValueError as error:
            raise HTTPException(status_code=404, detail="Job not found") from error
        job = jobs.get(parsed_id)
        if job is None:
            raise HTTPException(status_code=404, detail="Job not found")

        async def events() -> AsyncGenerator[str, None]:
            offset = 0
            terminal_statuses = {
                JobStatus.COMPLETED,
                JobStatus.FAILED,
                JobStatus.CANCELLED,
                JobStatus.TIMEOUT,
            }
            while True:
                while offset < len(job.stream_chunks):
                    chunk = job.stream_chunks[offset]
                    offset += 1
                    payload = json.dumps({"text": chunk}, ensure_ascii=True)
                    yield f"event: token\ndata: {payload}\n\n"
                if job.status in terminal_statuses:
                    payload = json.dumps(job.to_dict(), ensure_ascii=True)
                    yield f"event: complete\ndata: {payload}\n\n"
                    return
                await asyncio.sleep(0.05)

        return StreamingResponse(
            events(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.get("/api/v1/jobs/{job_id}")
    async def get_job(job_id: str) -> dict[str, object]:
        try:
            parsed_id = UUID(job_id)
        except ValueError as error:
            raise HTTPException(status_code=404, detail="Job not found") from error
        job = jobs.get(parsed_id)
        if job is None:
            raise HTTPException(status_code=404, detail="Job not found")
        return job.to_dict()

    @app.post("/api/v1/jobs/{job_id}/cancel")
    async def cancel_job(job_id: str) -> dict[str, object]:
        try:
            parsed_id = UUID(job_id)
        except ValueError as error:
            raise HTTPException(status_code=404, detail="Job not found") from error
        job = jobs.cancel(parsed_id)
        if job is None:
            raise HTTPException(status_code=404, detail="Job not found")
        return job.to_dict()

    @app.post("/api/v1/node/drain")
    async def drain() -> dict[str, str]:
        jobs.drain()
        return {"state": jobs.state}

    @app.post("/api/v1/node/resume")
    async def resume() -> dict[str, str]:
        jobs.resume()
        return {"state": jobs.state}

    return app