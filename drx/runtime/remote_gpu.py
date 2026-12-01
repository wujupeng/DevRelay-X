import ipaddress
import json
import logging
import os
import re
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import httpx
import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator

LOGGER = logging.getLogger(__name__)


class RemoteGpuNodeConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    endpoint: str
    ca_bundle_file: Path
    token_env_var: str = "DRX_REMOTE_GPU_NODE_TOKEN"
    expected_node_id: str = "Node-002"
    model_id: str = "mock-only-v1"
    connect_timeout_seconds: float = Field(default=5, gt=0, le=60)
    read_timeout_seconds: float = Field(default=120, gt=0, le=120)
    write_timeout_seconds: float = Field(default=15, gt=0, le=120)
    pool_timeout_seconds: float = Field(default=5, gt=0, le=60)
    poll_interval_seconds: float = Field(default=0.25, gt=0, le=10)
    job_timeout_seconds: int = Field(default=300, ge=1, le=1800)
    max_tokens: int = Field(default=4096, ge=1, le=8192)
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
        self._request_ids_by_job: dict[str, str] = {}
        self._submission_metadata: dict[str, tuple[bool, str]] = {}
        self._completed_jobs: dict[str, dict[str, Any]] = {}
        self._active_job_id: str | None = None

    def _request(
        self,
        method: str,
        path: str,
        *,
        json: dict[str, Any] | None = None,
        read_timeout_seconds: float | None = None,
        timeout_seconds: float | None = None,
    ) -> dict[str, Any]:
        timeout = None
        if read_timeout_seconds is not None or timeout_seconds is not None:
            phase_timeout = (
                timeout_seconds if timeout_seconds is not None else self.config.read_timeout_seconds
            )
            read_timeout = (
                read_timeout_seconds if read_timeout_seconds is not None else phase_timeout
            )
            timeout = httpx.Timeout(
                connect=max(
                    0.001,
                    min(self.config.connect_timeout_seconds, phase_timeout),
                ),
                read=max(0.001, min(self.config.read_timeout_seconds, read_timeout)),
                write=max(
                    0.001,
                    min(self.config.write_timeout_seconds, phase_timeout),
                ),
                pool=max(
                    0.001,
                    min(self.config.pool_timeout_seconds, phase_timeout),
                ),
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

    def list_models(self) -> list[dict[str, Any]]:
        payload = self._request("GET", "/api/v1/models")
        models = payload.get("models")
        if not isinstance(models, list) or not all(isinstance(item, dict) for item in models):
            raise RemoteGpuNodeError("Remote GPU node returned an invalid model list")
        return models

    def submit(
        self,
        prompt: str,
        *,
        timeout_seconds: int | None = None,
        request_id: UUID | None = None,
    ) -> str:
        bounded_timeout = (
            timeout_seconds if timeout_seconds is not None else self.config.job_timeout_seconds
        )
        if not 1 <= bounded_timeout <= self.config.job_timeout_seconds:
            raise ValueError("inference timeout must be within the configured job timeout")
        request_id_value = str(request_id or uuid4())
        payload = self._request(
            "POST",
            "/api/v1/inference",
            json={
                "request_id": request_id_value,
                "model": self.config.model_id,
                "prompt": prompt,
                "max_tokens": self.config.max_tokens,
                "temperature": self.config.temperature,
                "timeout_seconds": bounded_timeout,
            },
            read_timeout_seconds=bounded_timeout,
            timeout_seconds=bounded_timeout,
        )
        job_id = self._validate_job_payload(payload, request_id_value)
        self._request_ids_by_job[job_id] = request_id_value
        self._submission_metadata[job_id] = (
            payload["mock"],
            payload["inference_backend"],
        )
        return job_id

    def get_job(self, job_id: str) -> dict[str, Any]:
        return self._request("GET", f"/api/v1/jobs/{UUID(job_id)}")

    def cancel(self, job_id: str) -> dict[str, Any]:
        return self._request("POST", f"/api/v1/jobs/{UUID(job_id)}/cancel")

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
        mock = payload.get("mock")
        backend = payload.get("inference_backend")
        expected_mock = self.config.model_id == "mock-only-v1"
        expected_backend = "mock" if expected_mock else "ollama"
        if mock is not expected_mock or backend != expected_backend:
            raise RemoteGpuNodeError("Remote GPU inference backend did not match configuration")
        return normalized_job_id

    @staticmethod
    def _iter_sse_events(lines: Iterator[str]) -> Iterator[tuple[str, dict[str, Any]]]:
        event_name = "message"
        data_lines: list[str] = []
        for line in lines:
            if not line:
                if data_lines:
                    try:
                        payload = json.loads("\n".join(data_lines))
                    except json.JSONDecodeError as error:
                        raise RemoteGpuNodeError(
                            "Remote GPU stream contained malformed event data"
                        ) from error
                    if not isinstance(payload, dict):
                        raise RemoteGpuNodeError("Remote GPU stream event data was not an object")
                    yield event_name, payload
                event_name = "message"
                data_lines = []
            elif line.startswith(":"):
                continue
            else:
                field, separator, value = line.partition(":")
                if separator and value.startswith(" "):
                    value = value[1:]
                if field == "event":
                    event_name = value
                elif field == "data":
                    data_lines.append(value)
        if data_lines:
            raise RemoteGpuNodeError("Remote GPU stream ended during an SSE event")

    @staticmethod
    def _validate_event_identity(
        payload: dict[str, Any],
        request_id: str,
        job_id: str,
    ) -> None:
        if "request_id" in payload and payload["request_id"] != request_id:
            raise RemoteGpuNodeError("Remote GPU event request identity did not match")
        if "job_id" in payload and payload["job_id"] != job_id:
            raise RemoteGpuNodeError("Remote GPU event job identity did not match")

    def _cancel_job_after_failure(self, job_id: str) -> None:
        try:
            self.cancel(job_id)
        except RemoteGpuNodeError as error:
            LOGGER.warning(
                "Remote GPU job cancellation failed (job_id=%s, error_type=%s)",
                job_id,
                type(error).__name__,
            )

    def _stream_job(
        self,
        job_id: str,
        *,
        request_id: str,
        deadline: float,
    ) -> Iterator[str]:
        normalized_job_id = str(UUID(job_id))
        terminal_event = False
        completed = False
        response_chunks: list[str] = []
        expected_mock, expected_backend = self._submission_metadata.get(
            normalized_job_id,
            (
                self.config.model_id == "mock-only-v1",
                "mock" if self.config.model_id == "mock-only-v1" else "ollama",
            ),
        )
        self._active_job_id = normalized_job_id
        try:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise RemoteGpuInferenceTimeout("Remote GPU inference timed out")
            timeout = httpx.Timeout(
                connect=max(
                    0.001,
                    min(self.config.connect_timeout_seconds, remaining),
                ),
                read=max(0.001, min(self.config.read_timeout_seconds, remaining)),
                write=max(
                    0.001,
                    min(self.config.write_timeout_seconds, remaining),
                ),
                pool=max(
                    0.001,
                    min(self.config.pool_timeout_seconds, remaining),
                ),
            )
            path = f"/api/v1/jobs/{normalized_job_id}/stream"
            with self._client.stream(
                "GET",
                f"{self.config.endpoint}{path}",
                headers={
                    "Authorization": f"Bearer {self._token}",
                    "Accept": "text/event-stream",
                },
                timeout=timeout,
            ) as response:
                if not response.is_success:
                    raise RemoteGpuHttpError(response.status_code, path)
                content_type = response.headers.get("content-type", "")
                if content_type.split(";", maxsplit=1)[0].strip().lower() != "text/event-stream":
                    raise RemoteGpuNodeError("Remote GPU stream did not use text/event-stream")
                for event_name, payload in self._iter_sse_events(response.iter_lines()):
                    if time.monotonic() >= deadline:
                        raise RemoteGpuInferenceTimeout("Remote GPU inference timed out")
                    self._validate_event_identity(payload, request_id, normalized_job_id)
                    if event_name == "started":
                        continue
                    if event_name in {"token", "delta"}:
                        text = payload.get("text", payload.get("delta"))
                        if not isinstance(text, str):
                            raise RemoteGpuNodeError("Remote GPU token event was invalid")
                        if text:
                            response_chunks.append(text)
                            yield text
                    elif event_name in {"complete", "completed"}:
                        self._validate_job_payload(
                            payload,
                            request_id,
                            expected_job_id=normalized_job_id,
                        )
                        if (
                            payload["mock"] != expected_mock
                            or payload["inference_backend"] != expected_backend
                        ):
                            raise RemoteGpuNodeError(
                                "Remote GPU completion metadata did not match submission"
                            )
                        terminal_event = True
                        status = payload["status"]
                        if status != "COMPLETED":
                            error_code = payload.get("error_code")
                            classification = (
                                error_code
                                if isinstance(error_code, str)
                                and re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", error_code)
                                else status.lower()
                            )
                            if status == "TIMEOUT":
                                raise RemoteGpuInferenceTimeout(
                                    "Remote GPU job exceeded its configured timeout"
                                )
                            raise RemoteGpuJobError(
                                f"Remote inference ended with status {status} "
                                f"(error_code={classification})"
                            )
                        result = payload.get("response")
                        if not isinstance(result, str) or not result:
                            raise RemoteGpuNodeError(
                                "Completed job did not contain a valid response"
                            )
                        if result != "".join(response_chunks):
                            raise RemoteGpuNodeError(
                                "Remote GPU stream did not match the completed job result"
                            )
                        self._completed_jobs[normalized_job_id] = payload
                        completed = True
                        break
                    elif event_name == "error":
                        if payload.get("request_id") != request_id:
                            raise RemoteGpuNodeError(
                                "Remote GPU error request identity did not match"
                            )
                        payload_job_id = payload.get("job_id")
                        if payload_job_id is not None and payload_job_id != normalized_job_id:
                            raise RemoteGpuNodeError("Remote GPU error job identity did not match")
                        classification_value = payload.get(
                            "error_classification",
                            payload.get("error_code"),
                        )
                        if not isinstance(classification_value, str):
                            raise RemoteGpuNodeError("Remote GPU error event was invalid")
                        terminal_event = True
                        classification = (
                            classification_value
                            if re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", classification_value)
                            else "remote_job_error"
                        )
                        if classification.lower() == "timeout":
                            raise RemoteGpuInferenceTimeout(
                                "Remote GPU node reported an inference timeout"
                            )
                        raise RemoteGpuJobError(f"Remote GPU node reported {classification}")
                    else:
                        raise RemoteGpuNodeError("Remote GPU stream event type was unknown")
                if not completed:
                    if time.monotonic() >= deadline:
                        raise RemoteGpuInferenceTimeout("Remote GPU inference timed out")
                    raise RemoteGpuNodeError("Remote GPU stream ended before a completed event")
        except GeneratorExit:
            self._cancel_job_after_failure(normalized_job_id)
            raise
        except httpx.ReadTimeout as error:
            self._cancel_job_after_failure(normalized_job_id)
            raise RemoteGpuInferenceTimeout("Remote GPU inference timed out") from error
        except RemoteGpuHttpError:
            raise
        except RemoteGpuNodeError:
            if not terminal_event and not completed:
                self._cancel_job_after_failure(normalized_job_id)
            raise
        except httpx.HTTPError as error:
            self._cancel_job_after_failure(normalized_job_id)
            raise RemoteGpuConnectionError(
                f"HTTPS streaming request failed ({type(error).__name__})"
            ) from error
        finally:
            if self._active_job_id == normalized_job_id:
                self._active_job_id = None

    def wait_for_job(
        self,
        job_id: str,
        *,
        timeout_seconds: float | None = None,
    ) -> dict[str, Any]:
        normalized_job_id = str(UUID(job_id))
        request_id = self._request_ids_by_job.get(normalized_job_id)
        if request_id is None:
            raise RemoteGpuNodeError("No request identity is associated with this job")
        bounded_timeout = (
            timeout_seconds if timeout_seconds is not None else self.config.job_timeout_seconds
        )
        if bounded_timeout <= 0 or bounded_timeout > self.config.job_timeout_seconds:
            raise ValueError("job wait timeout must be within the configured job timeout")
        try:
            for _ in self._stream_job(
                normalized_job_id,
                request_id=request_id,
                deadline=time.monotonic() + bounded_timeout,
            ):
                pass
            result = self._completed_jobs.get(normalized_job_id)
            if result is None:
                raise RemoteGpuNodeError("Remote GPU job completed without a result")
            return result
        finally:
            self._request_ids_by_job.pop(normalized_job_id, None)
            self._submission_metadata.pop(normalized_job_id, None)
            self._completed_jobs.pop(normalized_job_id, None)

    def generate(self, prompt: str, *, timeout_seconds: int | None = None) -> str:
        return "".join(self.stream_generate(prompt, timeout_seconds=timeout_seconds))

    def stream_generate(
        self,
        prompt: str,
        *,
        timeout_seconds: int | None = None,
    ) -> Iterator[str]:
        request_timeout = (
            timeout_seconds if timeout_seconds is not None else self.config.job_timeout_seconds
        )
        if request_timeout <= 0 or request_timeout > self.config.job_timeout_seconds:
            raise ValueError("inference timeout must be within the configured job timeout")
        deadline = time.monotonic() + request_timeout
        request_id = uuid4()
        job_id = self.submit(
            prompt,
            timeout_seconds=request_timeout,
            request_id=request_id,
        )
        try:
            yield from self._stream_job(
                job_id,
                request_id=str(request_id),
                deadline=deadline,
            )
        finally:
            self._request_ids_by_job.pop(job_id, None)
            self._submission_metadata.pop(job_id, None)
            self._completed_jobs.pop(job_id, None)

    def shutdown(self) -> None:
        self._client.close()

    def __enter__(self) -> "RemoteGpuRuntimeAdapter":
        return self

    def __exit__(self, *_: object) -> None:
        self.shutdown()
