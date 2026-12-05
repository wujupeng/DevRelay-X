import ipaddress
import json
import math
import os
import re
import time
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import httpx
import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator

from drx.runtime.types import (
    GenerationResult,
    GpuDeviceMetrics,
    Message,
    RuntimeMetrics,
)

# Completion protocol version. v1 carried no done_reason; v2 requires the
# terminal complete frame to carry done=true and an allowed done_reason.
PROTOCOL_VERSION = 2
MIN_PROTOCOL_VERSION = PROTOCOL_VERSION
MAX_PROTOCOL_VERSION = PROTOCOL_VERSION
# Only a natural stop reason may be treated as a successful completion.
ALLOWED_DONE_REASONS = frozenset({"stop"})
# Explicit completion protocol per real (non-mock) backend. A real result whose
# backend is absent from this map has no supported protocol and fails closed.
REAL_BACKEND_DONE_REASONS: dict[str, frozenset[str]] = {"ollama": ALLOWED_DONE_REASONS}


class RemoteGpuNodeConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    endpoint: str
    ca_bundle_file: Path
    token_env_var: str = "DRX_REMOTE_GPU_NODE_TOKEN"
    expected_node_id: str = "Node-002"
    model_id: str = "mock-only-v1"
    connect_timeout_seconds: float = Field(default=5, gt=0, le=60)
    read_timeout_seconds: float = Field(default=10, gt=0, le=120)
    write_timeout_seconds: float = Field(default=15, gt=0, le=120)
    pool_timeout_seconds: float = Field(default=5, gt=0, le=60)
    poll_interval_seconds: float = Field(default=0.25, gt=0, le=10)
    job_timeout_seconds: int = Field(default=300, ge=1, le=1800)
    max_tokens: int = Field(default=4096, gt=0, le=8192)
    temperature: float = Field(default=0.1, ge=0, le=2)

    @field_validator("endpoint")
    @classmethod
    def require_https_endpoint(cls, value: str) -> str:
        parsed = urlsplit(value)
        if (
            parsed.scheme != "https"
            or not parsed.hostname
            or parsed.username
            or parsed.password
            or parsed.query
            or parsed.fragment
            or parsed.path not in {"", "/"}
        ):
            raise ValueError(
                "remote GPU endpoint must be a base HTTPS URL without credentials or path"
            )
        try:
            port = parsed.port
        except ValueError as error:
            raise ValueError("remote GPU endpoint must use TCP port 8765") from error
        if port != 8765:
            raise ValueError("remote GPU adapter is restricted to Agent TCP port 8765")
        try:
            address = ipaddress.ip_address(parsed.hostname)
        except ValueError as error:
            raise ValueError("remote GPU endpoint must use a private IPv4 address") from error
        if address.version != 4 or not address.is_private or address.is_loopback:
            raise ValueError("remote GPU endpoint must use a private IPv4 address")
        return value.rstrip("/")

    @field_validator("token_env_var")
    @classmethod
    def validate_token_env_var(cls, value: str) -> str:
        if not re.fullmatch(r"[A-Z_][A-Z0-9_]*", value):
            raise ValueError("token_env_var must be an uppercase environment variable name")
        return value

    @field_validator("ca_bundle_file")
    @classmethod
    def require_ca_bundle_path(cls, value: Path) -> Path:
        if not value.is_file():
            raise ValueError("ca_bundle_file must refer to a trusted CA bundle file")
        return value


def load_remote_gpu_config(path: str | Path) -> RemoteGpuNodeConfig:
    config_path = Path(path)
    try:
        content = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    except OSError as error:
        raise ValueError(f"Unable to read remote GPU config: {config_path}") from error
    if not isinstance(content, dict):
        raise ValueError("Remote GPU config must be a YAML mapping")
    if "ca_bundle_file" in content:
        content["ca_bundle_file"] = Path(
            os.path.expandvars(str(content["ca_bundle_file"]))
        ).expanduser()
    return RemoteGpuNodeConfig.model_validate(content)


class RemoteGpuNodeError(RuntimeError):
    """Base class for explicit remote-node failures."""


class RemoteGpuConnectionError(RemoteGpuNodeError):
    """The node could not be reached or its TLS connection was rejected."""


class RemoteGpuHttpError(RemoteGpuNodeError):
    def __init__(self, status_code: int, endpoint: str) -> None:
        self.status_code = status_code
        self.endpoint = endpoint
        super().__init__(f"Remote GPU node returned HTTP {status_code} for {endpoint}")


class RemoteGpuJobError(RemoteGpuNodeError):
    pass


class RemoteGpuInferenceTimeout(RemoteGpuNodeError):
    pass


class ProtocolVersionError(RemoteGpuNodeError):
    """The remote node's completion protocol version is incompatible."""

    def __init__(
        self,
        message: str,
        *,
        received: object = None,
        supported_min: int = MIN_PROTOCOL_VERSION,
        supported_max: int = MAX_PROTOCOL_VERSION,
    ) -> None:
        self.received = received
        self.supported_min = supported_min
        self.supported_max = supported_max
        super().__init__(message)


class UnsupportedRealBackendError(RemoteGpuNodeError):
    """A non-mock backend has no supported completion protocol."""


class RemoteGpuRuntimeAdapter:
    """Standalone, TLS-verifying adapter for the WindowsGpuNode HTTP API."""

    def __init__(
        self,
        config: RemoteGpuNodeConfig,
        *,
        auth_token: str | None = None,
    ) -> None:
        self.config = config
        token = auth_token if auth_token is not None else os.environ.get(config.token_env_var, "")
        if len(token) < 32:
            raise ValueError(
                f"{config.token_env_var} must contain a bearer token of at least 32 characters"
            )
        self._token = token
        timeout = httpx.Timeout(
            connect=config.connect_timeout_seconds,
            read=config.read_timeout_seconds,
            write=config.write_timeout_seconds,
            pool=config.pool_timeout_seconds,
        )
        self._client = httpx.Client(
            verify=str(config.ca_bundle_file),
            timeout=timeout,
            trust_env=False,
        )
        self._active_request_id: str | None = None
        self._active_job_id: str | None = None
        self._protocol_version: int | None = None
        self._last_execution_metadata: dict[str, Any] = {
            "runtime_type": "remote_gpu",
            "node_id": config.expected_node_id,
            "endpoint": config.endpoint,
            "model": config.model_id,
            "transport": "https",
            "stream": "sse",
            "mock": None,
            "inference_backend": None,
            "request_id": None,
            "job_id": None,
            "completion_status": "not_started",
            "error_classification": None,
            "done_reason": None,
            "token_usage": None,
        }

    @property
    def last_execution_metadata(self) -> dict[str, Any]:
        return dict(self._last_execution_metadata)

    def identify(self) -> dict[str, Any]:
        return {
            "type": "remote_gpu",
            "model": self.config.model_id,
            "endpoint": self.config.endpoint,
            "node_id": self.config.expected_node_id,
            "mock": None,
            "backend": None,
            "transport": "https",
            "stream": "sse",
        }

    def get_runtime_details(self) -> dict[str, Any]:
        health = self.connect()
        capabilities = self.get_capabilities()
        mock = capabilities.get("mock")
        if not isinstance(mock, bool):
            mock = self._configured_model_mock(self.list_models())
        return {
            "node_id": health["node_id"],
            "mock": mock,
            "backend": capabilities.get("inference_backend"),
            "transport": "https",
            "stream": "sse",
        }

    def capabilities(self) -> list[str]:
        payload = self.get_capabilities()
        features = payload.get("capabilities")
        if isinstance(features, list) and all(isinstance(item, str) for item in features):
            return features
        return ["text-generation", "streaming"]

    def _request(
        self,
        method: str,
        path: str,
        *,
        json: dict[str, Any] | None = None,
        read_timeout_seconds: float | None = None,
    ) -> dict[str, Any]:
        timeout = None
        if read_timeout_seconds is not None:
            timeout = httpx.Timeout(
                connect=self.config.connect_timeout_seconds,
                read=max(0.001, min(self.config.read_timeout_seconds, read_timeout_seconds)),
                write=self.config.write_timeout_seconds,
                pool=self.config.pool_timeout_seconds,
            )
        try:
            response = self._client.request(
                method,
                f"{self.config.endpoint}{path}",
                headers={"Authorization": f"Bearer {self._token}"},
                json=json,
                timeout=timeout,
            )
        except httpx.HTTPError as error:
            raise RemoteGpuConnectionError(
                f"HTTPS request to remote GPU node failed ({type(error).__name__})"
            ) from error
        if not response.is_success:
            raise RemoteGpuHttpError(response.status_code, path)
        try:
            payload = response.json()
        except ValueError as error:
            raise RemoteGpuNodeError(f"Remote GPU node returned invalid JSON for {path}") from error
        if not isinstance(payload, dict):
            raise RemoteGpuNodeError(f"Remote GPU node returned an invalid object for {path}")
        return payload

    @staticmethod
    def _parse_protocol_version(value: object) -> int:
        if isinstance(value, bool) or value is None:
            raise ProtocolVersionError(
                "Remote GPU node returned a non-numeric protocol_version",
                received=value,
            )
        if isinstance(value, int):
            return value
        if isinstance(value, str) and re.fullmatch(r"\d+", value.strip()):
            return int(value.strip())
        raise ProtocolVersionError(
            "Remote GPU node returned a non-numeric protocol_version",
            received=value,
        )

    def _check_protocol_version(self, capabilities: dict[str, Any]) -> int:
        if "protocol_version" not in capabilities:
            raise ProtocolVersionError(
                "Remote GPU node did not report protocol_version",
                received=None,
            )
        received = capabilities["protocol_version"]
        version = self._parse_protocol_version(received)
        if version < MIN_PROTOCOL_VERSION:
            raise ProtocolVersionError(
                f"Remote GPU completion protocol v{version} is older than the "
                f"required v{MIN_PROTOCOL_VERSION}",
                received=received,
            )
        if version > MAX_PROTOCOL_VERSION:
            raise ProtocolVersionError(
                f"Remote GPU completion protocol v{version} is newer than the "
                f"supported maximum v{MAX_PROTOCOL_VERSION}",
                received=received,
            )
        return version

    def _ensure_protocol_version(self) -> int:
        if self._protocol_version is None:
            capabilities = self.get_capabilities()
            self._protocol_version = self._check_protocol_version(capabilities)
        return self._protocol_version

    def connect(self) -> dict[str, Any]:
        health = self._request("GET", "/api/v1/health")
        if health.get("node_id") != self.config.expected_node_id:
            raise RemoteGpuNodeError("Connected node identity did not match configuration")
        if health.get("status") != "ok":
            raise RemoteGpuNodeError("Remote node is not reporting a healthy state")
        self._ensure_protocol_version()
        return health

    def health_check(self) -> bool:
        try:
            self.connect()
        except RemoteGpuNodeError:
            return False
        return True

    def get_capabilities(self) -> dict[str, Any]:
        return self._request("GET", "/api/v1/capabilities")

    def get_metrics(self) -> dict[str, Any]:
        return self._request("GET", "/api/v1/metrics")

    def _configured_model_mock(self, models: list[dict[str, Any]]) -> bool | None:
        for model in models:
            model_id = _string_or_none(model.get("id", model.get("name")))
            if model_id == self.config.model_id:
                mock = model.get("mock")
                return mock if isinstance(mock, bool) else None
        return None

    def metrics(self) -> RuntimeMetrics:
        started = time.perf_counter()
        payload = self.get_metrics()
        capabilities = self.get_capabilities()
        models = self.list_models()
        mock = capabilities.get("mock")
        if not isinstance(mock, bool):
            mock = self._configured_model_mock(models)
        hardware = payload.get("hardware")
        nvidia = (
            hardware.get("nvidia", hardware.get("gpu"))
            if isinstance(hardware, dict)
            else None
        )
        raw_devices = (
            nvidia.get("devices") if isinstance(nvidia, dict) else None
        )
        devices: list[GpuDeviceMetrics] = []
        if isinstance(raw_devices, list):
            for item in raw_devices:
                if not isinstance(item, dict):
                    continue
                devices.append(
                    GpuDeviceMetrics(
                        vendor="NVIDIA",
                        model=_string_or_none(item.get("name")),
                        total_vram_bytes=_bytes_from_metric(
                            item, "memory_total_mib", "memory_bytes"
                        ),
                        available_vram_bytes=_bytes_from_metric(
                            item, "memory_free_mib", "memory_free_bytes"
                        ),
                        utilization_percent=_float_or_none(
                            item.get("utilization_percent")
                        ),
                    )
                )
        active_requests = _int_or_none(
            payload.get("active_jobs", payload.get("active_requests"))
        )
        concurrency_limit = _int_or_none(
            capabilities.get("max_concurrent_jobs")
        )
        feature_list = capabilities.get("capabilities")
        context_error = _string_or_none(
            capabilities.get("context_probe_error")
        )
        return RuntimeMetrics(
            latency_ms=(time.perf_counter() - started) * 1000,
            gpu_devices=tuple(devices),
            model_inventory=tuple(
                model_name
                for model in models
                if (
                    model_name := _string_or_none(
                        model.get("id", model.get("name"))
                    )
                )
            ),
            concurrency_limit=concurrency_limit,
            active_requests=active_requests,
            capabilities=(
                tuple(item for item in feature_list if isinstance(item, str))
                if isinstance(feature_list, list)
                else ()
            ),
            mock=mock if isinstance(mock, bool) else None,
            inference_backend=_string_or_none(
                capabilities.get("inference_backend")
            ),
            max_context_tokens=_int_or_none(
                capabilities.get("max_context_tokens")
            ),
            context_error_classification=context_error,
            source="remote-node-api",
        )

    def list_models(self) -> list[dict[str, Any]]:
        payload = self._request("GET", "/api/v1/models")
        models = payload.get("models")
        if not isinstance(models, list) or not all(isinstance(item, dict) for item in models):
            raise RemoteGpuNodeError("Remote GPU node returned an invalid model list")
        return models

    def estimate_capability(self, task: str) -> dict[str, Any]:
        return {
            "model": self.config.model_id,
            "estimated_input_characters": len(task),
            "requires_model_judgement": True,
        }

    @staticmethod
    def _sse_event(event: str | None, data_lines: list[str]) -> tuple[str, dict[str, Any]]:
        if event is None or not data_lines:
            raise RemoteGpuNodeError("Remote GPU stream contained a malformed event")
        try:
            payload = json.loads("\n".join(data_lines))
        except json.JSONDecodeError as error:
            raise RemoteGpuNodeError("Remote GPU stream contained malformed JSON") from error
        if not isinstance(payload, dict):
            raise RemoteGpuNodeError("Remote GPU stream event must contain an object")
        return event, payload

    @classmethod
    def _iter_sse_events(cls, lines: Iterator[str]) -> Iterator[tuple[str, dict[str, Any]]]:
        event_name: str | None = None
        data_lines: list[str] = []
        for line in lines:
            if not line:
                if event_name is not None or data_lines:
                    yield cls._sse_event(event_name, data_lines)
                event_name = None
                data_lines = []
            elif line.startswith(":"):
                continue
            elif line.startswith("event:"):
                event_name = line[6:].strip()
            elif line.startswith("data:"):
                data_lines.append(line[5:].lstrip())
        if event_name is not None or data_lines:
            yield cls._sse_event(event_name, data_lines)

    def _validate_job_payload(
        self,
        payload: dict[str, Any],
        request_id: str,
        *,
        expected_job_id: str | None = None,
    ) -> str:
        if payload.get("request_id") != request_id:
            raise RemoteGpuNodeError("Remote GPU job request identity did not match")
        if payload.get("model") != self.config.model_id:
            raise RemoteGpuNodeError("Remote GPU job model did not match configuration")
        job_id = payload.get("job_id")
        if not isinstance(job_id, str):
            raise RemoteGpuNodeError("Remote node did not return a valid job ID")
        try:
            normalized_job_id = str(UUID(job_id))
        except ValueError as error:
            raise RemoteGpuNodeError("Remote node returned an invalid job ID") from error
        if expected_job_id is not None and normalized_job_id != expected_job_id:
            raise RemoteGpuNodeError("Remote GPU job identity did not match")
        status = payload.get("status")
        if not isinstance(status, str) or status not in {
            "QUEUED",
            "RUNNING",
            "COMPLETED",
            "FAILED",
            "CANCELLED",
            "TIMEOUT",
        }:
            raise RemoteGpuNodeError("Remote GPU node returned an unknown job state")
        if not isinstance(payload.get("mock"), bool):
            raise RemoteGpuNodeError("Remote GPU job mock status was invalid")
        if not isinstance(payload.get("inference_backend"), str):
            raise RemoteGpuNodeError("Remote GPU job backend was invalid")
        return normalized_job_id

    @staticmethod
    def _inference_request_body(
        prompt: str,
        *,
        request_id: str,
        model_id: str,
        timeout_seconds: int,
        max_tokens: int,
        temperature: float,
        response_format: dict[str, Any] | str | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "request_id": request_id,
            "model": model_id,
            "prompt": prompt,
            "max_tokens": max_tokens,
            "temperature": temperature,
            "timeout_seconds": timeout_seconds,
        }
        if response_format is not None:
            body["response_format"] = response_format
        return body

    def _submit_inference(
        self,
        prompt: str,
        *,
        request_id: str,
        timeout_seconds: int,
        max_tokens: int,
        temperature: float,
        response_format: dict[str, Any] | str | None = None,
    ) -> tuple[dict[str, Any], str]:
        payload = self._request(
            "POST",
            "/api/v1/inference",
            json=self._inference_request_body(
                prompt,
                request_id=request_id,
                model_id=self.config.model_id,
                timeout_seconds=timeout_seconds,
                max_tokens=max_tokens,
                temperature=temperature,
                response_format=response_format,
            ),
        )
        return payload, self._validate_job_payload(payload, request_id)

    def cancel(self, request_id: str | None = None) -> bool:
        target = request_id or self._active_request_id
        if target is None or target != self._active_request_id:
            return False
        job_id = self._active_job_id
        if job_id is None:
            return False
        payload = self.cancel_job(job_id)
        return payload.get("cancelled") is True or payload.get("status") in {
            "CANCELLED",
            "CANCEL_REQUESTED",
        }

    def cancel_job(self, job_id: str) -> dict[str, Any]:
        return self._request("POST", f"/api/v1/jobs/{UUID(job_id)}/cancel")

    def submit(
        self,
        prompt: str,
        *,
        timeout_seconds: int | None = None,
        request_id: UUID | None = None,
    ) -> str:
        bounded_timeout = (
            timeout_seconds
            if timeout_seconds is not None
            else self.config.job_timeout_seconds
        )
        if not 1 <= bounded_timeout <= self.config.job_timeout_seconds:
            raise ValueError("inference timeout must be within the configured job timeout")
        self._ensure_protocol_version()
        payload, job_id = self._submit_inference(
            prompt,
            request_id=str(request_id or uuid4()),
            timeout_seconds=bounded_timeout,
            max_tokens=64,
            temperature=0.2,
        )
        return job_id

    def get_job(self, job_id: str) -> dict[str, Any]:
        return self._request("GET", f"/api/v1/jobs/{UUID(job_id)}")

    def wait_for_job(
        self,
        job_id: str,
        *,
        timeout_seconds: float | None = None,
    ) -> dict[str, Any]:
        if timeout_seconds is not None and timeout_seconds <= 0:
            raise ValueError("job wait timeout must be greater than zero")
        deadline = time.monotonic() + (
            timeout_seconds
            if timeout_seconds is not None
            else self.config.job_timeout_seconds
        )
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                self.cancel_job(job_id)
                raise RemoteGpuInferenceTimeout(
                    "Remote inference exceeded its caller deadline; cancellation was requested"
                )
            try:
                job = self._request(
                    "GET",
                    f"/api/v1/jobs/{UUID(job_id)}",
                    read_timeout_seconds=remaining,
                )
            except RemoteGpuConnectionError as error:
                if isinstance(error.__cause__, httpx.ReadTimeout) and time.monotonic() >= deadline:
                    self.cancel_job(job_id)
                    raise RemoteGpuInferenceTimeout(
                        "Remote inference exceeded its caller deadline; cancellation was requested"
                    ) from error
                raise
            status = job.get("status")
            if status in {"COMPLETED", "FAILED", "CANCELLED", "TIMEOUT"}:
                if status != "COMPLETED":
                    raise RemoteGpuJobError(
                        f"Remote inference ended with status {status} "
                        f"(error_code={job.get('error_code')})"
                    )
                response = job.get("response")
                if not isinstance(response, str) or not response:
                    raise RemoteGpuNodeError(
                        "Completed job did not contain a valid response"
                    )
                if job.get("done") is not True:
                    raise RemoteGpuNodeError("Completed job did not report done=true")
                if job.get("completion_status") != "completed":
                    raise RemoteGpuNodeError(
                        "Completed job did not report completion_status=completed"
                    )
                if job.get("mock") is not True:
                    backend = job.get("inference_backend")
                    allowed = REAL_BACKEND_DONE_REASONS.get(backend)
                    if allowed is None:
                        raise UnsupportedRealBackendError(
                            "Real inference backend "
                            f"{backend!r} has no supported completion protocol"
                        )
                    done_reason = job.get("done_reason")
                    if not isinstance(done_reason, str) or not done_reason:
                        raise RemoteGpuNodeError("Completed job is missing done_reason")
                    if done_reason not in allowed:
                        raise RemoteGpuJobError(
                            "Remote inference ended with unsupported done_reason "
                            f"{done_reason!r} for backend {backend!r}"
                        )
                return job
            if status not in {"QUEUED", "RUNNING"}:
                raise RemoteGpuNodeError("Remote GPU node returned an unknown job state")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                self.cancel_job(job_id)
                raise RemoteGpuInferenceTimeout(
                    "Remote inference exceeded its caller deadline; cancellation was requested"
                )
            time.sleep(min(self.config.poll_interval_seconds, remaining))

    def _stream_generate(
        self,
        prompt: str,
        *,
        timeout_seconds: float | None,
        response_format: dict[str, Any] | str | None = None,
    ) -> Iterator[str]:
        request_id = str(uuid4())
        started_at = datetime.now(UTC).isoformat()
        request_timeout = (
            timeout_seconds
            if timeout_seconds is not None
            else self.config.job_timeout_seconds
        )
        if request_timeout <= 0 or request_timeout > self.config.job_timeout_seconds:
            raise ValueError("inference timeout must be within the configured job timeout")
        deadline = time.monotonic() + request_timeout
        self._active_request_id = request_id
        self._active_job_id = None
        self._last_execution_metadata = {
            "runtime_type": "remote_gpu",
            "node_id": self.config.expected_node_id,
            "endpoint": self.config.endpoint,
            "model": self.config.model_id,
            "request_id": request_id,
            "job_id": None,
            "transport": "https",
            "stream": "sse",
            "mock": None,
            "inference_backend": None,
            "started_at": started_at,
            "ended_at": None,
            "completion_status": "running",
            "error_classification": None,
            "done_reason": None,
            "token_usage": None,
        }
        job_id: str | None = None
        terminal_event = False
        completed = False
        response_chunks: list[str] = []
        try:
            self._ensure_protocol_version()
            job, job_id = self._submit_inference(
                prompt,
                request_id=request_id,
                timeout_seconds=math.ceil(request_timeout),
                max_tokens=self.config.max_tokens,
                temperature=self.config.temperature,
                response_format=response_format,
            )
            self._active_job_id = job_id
            self._last_execution_metadata.update(
                {
                    "job_id": job_id,
                    "mock": job["mock"],
                    "inference_backend": job["inference_backend"],
                }
            )
            timeout = httpx.Timeout(
                connect=self.config.connect_timeout_seconds,
                read=request_timeout,
                write=self.config.write_timeout_seconds,
                pool=self.config.pool_timeout_seconds,
            )
            with self._client.stream(
                "GET",
                f"{self.config.endpoint}/api/v1/jobs/{job_id}/stream",
                headers={
                    "Authorization": f"Bearer {self._token}",
                    "Accept": "text/event-stream",
                },
                timeout=timeout,
            ) as response:
                if not response.is_success:
                    raise RemoteGpuHttpError(
                        response.status_code,
                        f"/api/v1/jobs/{job_id}/stream",
                    )
                if "text/event-stream" not in response.headers.get("content-type", ""):
                    raise RemoteGpuNodeError(
                        "Remote GPU stream did not use text/event-stream"
                    )
                for event_name, payload in self._iter_sse_events(response.iter_lines()):
                    if time.monotonic() >= deadline:
                        raise RemoteGpuInferenceTimeout("Remote GPU inference timed out")
                    if event_name == "token":
                        if completed or terminal_event:
                            raise RemoteGpuNodeError(
                                "Remote GPU stream sent a token event after the terminal event"
                            )
                        text = payload.get("text")
                        if not isinstance(text, str):
                            raise RemoteGpuNodeError("Remote GPU token event was invalid")
                        if text:
                            response_chunks.append(text)
                            yield text
                    elif event_name == "complete":
                        if terminal_event:
                            raise RemoteGpuNodeError(
                                "Remote GPU stream sent a duplicate terminal event"
                            )
                        terminal_event = True
                        self._validate_job_payload(
                            payload,
                            request_id,
                            expected_job_id=job_id,
                        )
                        if (
                            payload["mock"] != self._last_execution_metadata["mock"]
                            or payload["inference_backend"]
                            != self._last_execution_metadata["inference_backend"]
                        ):
                            raise RemoteGpuNodeError(
                                "Remote GPU completion metadata did not match submission"
                            )
                        status = payload["status"]
                        if status != "COMPLETED":
                            error_code = payload.get("error_code")
                            classification = (
                                error_code
                                if isinstance(error_code, str)
                                and re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", error_code)
                                else status.lower()
                            )
                            ended_at = payload.get("completed_at")
                            self._last_execution_metadata.update(
                                {
                                    "ended_at": (
                                        ended_at
                                        if isinstance(ended_at, str)
                                        else datetime.now(UTC).isoformat()
                                    ),
                                    "completion_status": (
                                        "cancelled" if status == "CANCELLED" else "error"
                                    ),
                                    "error_classification": classification,
                                }
                            )
                            if status == "TIMEOUT":
                                raise RemoteGpuInferenceTimeout(
                                    "Remote GPU job exceeded its configured timeout"
                                )
                            raise RemoteGpuJobError(
                                f"Remote inference ended with status {status} "
                                f"(error_code={classification})"
                            )
                        done = payload.get("done")
                        done_reason = payload.get("done_reason")
                        completion_status = payload.get("completion_status")
                        if done is not True:
                            raise RemoteGpuNodeError(
                                "Completed job did not report done=true"
                            )
                        if completion_status != "completed":
                            raise RemoteGpuNodeError(
                                "Completed job did not report completion_status=completed"
                            )
                        is_mock = self._last_execution_metadata["mock"] is True
                        backend = self._last_execution_metadata["inference_backend"]
                        if not is_mock:
                            allowed = REAL_BACKEND_DONE_REASONS.get(backend)
                            if allowed is None:
                                raise UnsupportedRealBackendError(
                                    "Real inference backend "
                                    f"{backend!r} has no supported completion protocol"
                                )
                            if not isinstance(done_reason, str) or not done_reason:
                                raise RemoteGpuNodeError(
                                    "Completed job is missing done_reason"
                                )
                            if done_reason not in allowed:
                                raise RemoteGpuJobError(
                                    "Remote inference ended with unsupported done_reason "
                                    f"{done_reason!r} for backend {backend!r}"
                                )
                        result = payload.get("response")
                        if not isinstance(result, str):
                            raise RemoteGpuNodeError(
                                "Completed job did not contain a valid response"
                            )
                        if result != "".join(response_chunks):
                            raise RemoteGpuNodeError(
                                "Remote GPU stream did not match the completed job result"
                            )
                        usage = payload.get("usage")
                        if (
                            self._last_execution_metadata["mock"] is False
                            and self._last_execution_metadata["inference_backend"] == "ollama"
                            and isinstance(usage, dict)
                            and set(usage) == {"prompt_tokens", "completion_tokens"}
                            and all(
                                isinstance(value, int)
                                and not isinstance(value, bool)
                                and value >= 0
                                for value in usage.values()
                            )
                        ):
                            self._last_execution_metadata["token_usage"] = usage
                        metrics = payload.get("metrics")
                        duration_ms = (
                            _int_or_none(metrics.get("duration_ms"))
                            if isinstance(metrics, dict)
                            else None
                        )
                        started_at_remote = payload.get("started_at")
                        ended_at_remote = payload.get("completed_at")
                        self._last_execution_metadata.update(
                            {
                                "started_at": (
                                    started_at_remote
                                    if isinstance(started_at_remote, str)
                                    else started_at
                                ),
                                "ended_at": (
                                    ended_at_remote
                                    if isinstance(ended_at_remote, str)
                                    else datetime.now(UTC).isoformat()
                                ),
                                "duration_ms": duration_ms,
                                "done_reason": done_reason,
                                "completion_status": (
                                    completion_status
                                    if isinstance(completion_status, str)
                                    else "completed"
                                ),
                            }
                        )
                        completed = True
                    elif event_name == "error":
                        if terminal_event:
                            raise RemoteGpuNodeError(
                                "Remote GPU stream sent a duplicate terminal event"
                            )
                        terminal_event = True
                        if payload.get("request_id") != request_id:
                            raise RemoteGpuNodeError(
                                "Remote GPU error request identity did not match"
                            )
                        payload_job_id = payload.get("job_id")
                        if payload_job_id is not None and payload_job_id != job_id:
                            raise RemoteGpuNodeError(
                                "Remote GPU error job identity did not match"
                            )
                        raw_classification = payload.get(
                            "error_classification",
                            payload.get("error_code"),
                        )
                        if not isinstance(raw_classification, str):
                            raise RemoteGpuNodeError("Remote GPU error event was invalid")
                        classification = (
                            raw_classification
                            if re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", raw_classification)
                            else "remote_job_error"
                        )
                        self._last_execution_metadata.update(
                            {
                                "ended_at": datetime.now(UTC).isoformat(),
                                "completion_status": "error",
                                "error_classification": classification,
                            }
                        )
                        if classification == "timeout":
                            raise RemoteGpuInferenceTimeout(
                                "Remote GPU node reported an inference timeout"
                            )
                        raise RemoteGpuJobError(
                            f"Remote GPU node reported {classification}"
                        )
                    else:
                        raise RemoteGpuNodeError("Remote GPU stream event type was unknown")
                if not completed:
                    raise RemoteGpuNodeError(
                        "Remote GPU stream ended before a completed event"
                    )
        except GeneratorExit:
            if not completed:
                self._last_execution_metadata.update(
                    {
                        "ended_at": datetime.now(UTC).isoformat(),
                        "completion_status": "cancelled",
                    }
                )
                if job_id is not None:
                    self._cancel_job_after_failure(job_id)
            raise
        except httpx.ReadTimeout as error:
            self._last_execution_metadata.update(
                {
                    "ended_at": datetime.now(UTC).isoformat(),
                    "completion_status": "error",
                    "error_classification": "timeout",
                }
            )
            if job_id is not None:
                self._cancel_job_after_failure(job_id)
            raise RemoteGpuInferenceTimeout("Remote GPU inference timed out") from error
        except RemoteGpuNodeError as error:
            if self._last_execution_metadata["completion_status"] == "running":
                self._last_execution_metadata.update(
                    {
                        "ended_at": datetime.now(UTC).isoformat(),
                        "completion_status": "error",
                        "error_classification": type(error).__name__,
                    }
                )
            if job_id is not None and not terminal_event and not completed:
                self._cancel_job_after_failure(job_id)
            raise
        except httpx.HTTPError as error:
            self._last_execution_metadata.update(
                {
                    "ended_at": datetime.now(UTC).isoformat(),
                    "completion_status": "error",
                    "error_classification": "connection_error",
                }
            )
            if job_id is not None:
                self._cancel_job_after_failure(job_id)
            raise RemoteGpuConnectionError(
                f"HTTPS streaming request failed ({type(error).__name__})"
            ) from error
        finally:
            if self._active_request_id == request_id:
                self._active_request_id = None
            if self._active_job_id == job_id:
                self._active_job_id = None

    def _cancel_job_after_failure(self, job_id: str) -> None:
        try:
            self.cancel_job(job_id)
        except RemoteGpuNodeError as error:
            self._last_execution_metadata["cancellation_error_classification"] = (
                type(error).__name__
            )

    def generate(self, prompt: str, *, timeout_seconds: int | None = None) -> str:
        return "".join(
            self._stream_generate(prompt, timeout_seconds=timeout_seconds)
        )

    def generate_structured(
        self,
        prompt: str,
        response_format: dict[str, Any] | str,
        *,
        timeout_seconds: int | None = None,
    ) -> str:
        return "".join(
            self._stream_generate(
                prompt,
                timeout_seconds=timeout_seconds,
                response_format=response_format,
            )
        )

    def stream_generate(
        self,
        prompt: str,
        *,
        timeout_seconds: float | None = None,
    ) -> Iterator[str]:
        return self._stream_generate(prompt, timeout_seconds=timeout_seconds)

    def stream(self, prompt: str) -> Iterator[str]:
        return self.stream_generate(prompt)

    def generate_with_tools(
        self,
        prompt: str,
        tools: list[dict[str, Any]] | None = None,
        *,
        history: list[Message] | None = None,
    ) -> GenerationResult:

        if tools or history:
            raise NotImplementedError(
                "Remote GPU runtime does not support tools or conversation history"
            )
        return GenerationResult(content=self.generate(prompt))

    def shutdown(self) -> None:
        self._client.close()

    def __enter__(self) -> "RemoteGpuRuntimeAdapter":
        return self

    def __exit__(self, *_: object) -> None:
        self.shutdown()


def _string_or_none(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def _int_or_none(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _float_or_none(value: object) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    return None


def _bytes_from_metric(
    payload: dict[str, Any],
    mib_key: str,
    bytes_key: str,
) -> int | None:
    byte_value = _int_or_none(payload.get(bytes_key))
    if byte_value is not None:
        return byte_value
    mib_value = _float_or_none(payload.get(mib_key))
    if mib_value is not None and mib_value >= 0:
        return int(mib_value * 1024 * 1024)
    return None
