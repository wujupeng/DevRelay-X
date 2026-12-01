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
        super().__init__(f"Remote GPU node returned HTTP {status_code} for {endpoint}")


class RemoteGpuJobError(RemoteGpuNodeError):
    pass


class RemoteGpuInferenceTimeout(RemoteGpuNodeError):
    pass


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
            "completion_status": "not_started",
            "error_classification": None,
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

    def connect(self) -> dict[str, Any]:
        health = self._request("GET", "/api/v1/health")
        if health.get("node_id") != self.config.expected_node_id:
            raise RemoteGpuNodeError("Connected node identity did not match configuration")
        if health.get("status") != "ok":
            raise RemoteGpuNodeError("Remote node is not reporting a healthy state")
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

    def _cancel_request(self, request_id: str) -> bool:
        payload = self._request("POST", f"/api/v1/inference/{UUID(request_id)}/cancel")
        return payload.get("cancelled") is True

    def cancel(self, request_id: str | None = None) -> bool:
        target = request_id or self._active_request_id
        if target is None:
            return False
        try:
            return self._cancel_request(target)
        finally:
            if target == self._active_request_id:
                self._active_request_id = None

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
        payload = self._request(
            "POST",
            "/api/v1/inference",
            json={
                "request_id": str(request_id or uuid4()),
                "model": self.config.model_id,
                "prompt": prompt,
                "max_tokens": 64,
                "temperature": 0.2,
                "timeout_seconds": bounded_timeout,
            },
        )
        job_id = payload.get("job_id")
        if not isinstance(job_id, str):
            raise RemoteGpuNodeError("Remote node did not return a valid job ID")
        try:
            return str(UUID(job_id))
        except ValueError as error:
            raise RemoteGpuNodeError("Remote node returned an invalid job ID") from error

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
        self._last_execution_metadata = {
            "runtime_type": "remote_gpu",
            "node_id": self.config.expected_node_id,
            "endpoint": self.config.endpoint,
            "model": self.config.model_id,
            "request_id": request_id,
            "transport": "https",
            "stream": "sse",
            "mock": None,
            "inference_backend": None,
            "started_at": started_at,
            "ended_at": None,
            "completion_status": "running",
            "error_classification": None,
            "token_usage": None,
        }
        started_event = False
        completed = False
        try:
            timeout = httpx.Timeout(
                connect=self.config.connect_timeout_seconds,
                read=request_timeout,
                write=self.config.write_timeout_seconds,
                pool=self.config.pool_timeout_seconds,
            )
            with self._client.stream(
                "POST",
                f"{self.config.endpoint}/api/v1/inference/stream",
                headers={
                    "Authorization": f"Bearer {self._token}",
                    "Accept": "text/event-stream",
                },
                json={
                    "request_id": request_id,
                    "model": self.config.model_id,
                    "prompt": prompt,
                    "max_tokens": self.config.max_tokens,
                    "temperature": self.config.temperature,
                    "timeout_seconds": math.ceil(request_timeout),
                },
                timeout=timeout,
            ) as response:
                if not response.is_success:
                    raise RemoteGpuHttpError(
                        response.status_code,
                        "/api/v1/inference/stream",
                    )
                if "text/event-stream" not in response.headers.get("content-type", ""):
                    raise RemoteGpuNodeError(
                        "Remote GPU stream did not use text/event-stream"
                    )
                for event_name, payload in self._iter_sse_events(response.iter_lines()):
                    if time.monotonic() >= deadline:
                        raise RemoteGpuInferenceTimeout("Remote GPU inference timed out")
                    if payload.get("request_id") != request_id:
                        raise RemoteGpuNodeError(
                            "Remote GPU stream request identity did not match"
                        )
                    if event_name == "started":
                        if (
                            started_event
                            or not isinstance(payload.get("mock"), bool)
                            or payload.get("node_id") != self.config.expected_node_id
                            or payload.get("model") != self.config.model_id
                            or not isinstance(payload.get("inference_backend"), str)
                        ):
                            raise RemoteGpuNodeError("Remote GPU started event was invalid")
                        started_event = True
                        self._last_execution_metadata.update(
                            {
                                "node_id": payload.get("node_id", self.config.expected_node_id),
                                "model": payload.get("model", self.config.model_id),
                                "mock": payload["mock"],
                                "inference_backend": payload.get("inference_backend"),
                            }
                        )
                    elif event_name in {"token", "delta"}:
                        delta = payload.get("delta")
                        if not started_event or not isinstance(delta, str):
                            raise RemoteGpuNodeError("Remote GPU token event was invalid")
                        if delta:
                            yield delta
                    elif event_name == "completed":
                        if (
                            not started_event
                            or payload.get("status") != "completed"
                            or payload.get("mock") != self._last_execution_metadata["mock"]
                            or payload.get("inference_backend")
                            != self._last_execution_metadata["inference_backend"]
                        ):
                            raise RemoteGpuNodeError("Remote GPU completion event was invalid")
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
                        self._last_execution_metadata.update(
                            {
                                "ended_at": payload.get("ended_at"),
                                "completion_status": "completed",
                            }
                        )
                        completed = True
                        break
                    elif event_name == "error":
                        classification = payload.get("error_classification")
                        if not isinstance(classification, str):
                            raise RemoteGpuNodeError("Remote GPU error event was invalid")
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
                self._cancel_request(request_id)
            raise
        except httpx.ReadTimeout as error:
            self._last_execution_metadata.update(
                {
                    "ended_at": datetime.now(UTC).isoformat(),
                    "completion_status": "error",
                    "error_classification": "timeout",
                }
            )
            self._cancel_request(request_id)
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
                if started_event:
                    self._cancel_request(request_id)
            raise
        except httpx.HTTPError as error:
            self._last_execution_metadata.update(
                {
                    "ended_at": datetime.now(UTC).isoformat(),
                    "completion_status": "error",
                    "error_classification": "connection_error",
                }
            )
            self._cancel_request(request_id)
            raise RemoteGpuConnectionError(
                f"HTTPS streaming request failed ({type(error).__name__})"
            ) from error
        finally:
            if self._active_request_id == request_id:
                self._active_request_id = None

    def generate(self, prompt: str, *, timeout_seconds: int | None = None) -> str:
        return "".join(
            self._stream_generate(prompt, timeout_seconds=timeout_seconds)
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
