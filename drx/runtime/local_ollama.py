"""Loopback-only Ollama runtime for local GPU nodes."""

import json
import threading
import time
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import httpx

from drx.hardware import discover_node_hardware
from drx.runtime.config import RuntimeConfig
from drx.runtime.types import (
    GenerationResult,
    GpuDeviceMetrics,
    Message,
    RuntimeMetrics,
    ToolCall,
)

HardwareProbe = Callable[[], dict[str, Any]]


class LocalOllamaRuntimeAdapter:
    """Uses the local Ollama HTTP API without exposing it beyond loopback."""

    def __init__(
        self,
        config: RuntimeConfig,
        *,
        hardware_probe: HardwareProbe | None = None,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        if config.type != "local_gpu":
            raise ValueError("LocalOllamaRuntimeAdapter requires type=local_gpu")
        self.config = config
        self.node_id = config.node_id or "local-gpu"
        self._base_url = config.endpoint.rstrip("/")
        self._hardware_probe = hardware_probe or discover_node_hardware
        self._client = httpx.Client(
            timeout=config.timeout_seconds,
            trust_env=False,
            transport=transport,
        )
        self._lock = threading.Lock()
        self._active_request_id: str | None = None
        self._active_response: httpx.Response | None = None
        self._cancel_event: threading.Event | None = None
        self._last_execution_metadata: dict[str, Any] = {
            "runtime_type": "local_gpu",
            "node_id": self.node_id,
            "endpoint": self._base_url,
            "model": config.model,
            "transport": "http",
            "stream": "ollama_ndjson",
            "mock": False,
            "inference_backend": "ollama",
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
            "type": "local_gpu",
            "node_id": self.node_id,
            "model": self.config.model,
            "endpoint": self._base_url,
            "mock": False,
            "backend": "ollama",
            "transport": "http",
            "stream": "ollama_ndjson",
        }

    def capabilities(self) -> list[str]:
        return ["text-generation", "streaming", "cancellation", "ollama"]

    def health_check(self) -> bool:
        try:
            response = self._client.get(f"{self._base_url}/api/tags")
        except httpx.HTTPError:
            return False
        if not response.is_success:
            return False
        try:
            payload = response.json()
        except ValueError:
            return False
        return isinstance(payload, dict) and isinstance(payload.get("models"), list)

    def list_models(self) -> list[dict[str, Any]]:
        response = self._client.get(f"{self._base_url}/api/tags")
        response.raise_for_status()
        try:
            payload = response.json()
            raw_models = payload["models"]
        except (KeyError, TypeError, ValueError) as error:
            raise ValueError("Ollama returned an invalid model list") from error
        if not isinstance(raw_models, list):
            raise ValueError("Ollama returned an invalid model list")
        models: list[dict[str, Any]] = []
        for item in raw_models:
            if not isinstance(item, dict):
                raise ValueError("Ollama returned an invalid model entry")
            model_name = item.get("name")
            if not isinstance(model_name, str) or not model_name:
                raise ValueError("Ollama returned a model without a name")
            models.append(
                {
                    "id": model_name,
                    "name": model_name,
                    "source": "ollama",
                    "mock": False,
                }
            )
        return models

    def metrics(self) -> RuntimeMetrics:
        started = time.perf_counter()
        hardware = self._hardware_probe()
        gpu_data = hardware.get("gpu")
        raw_devices = gpu_data.get("devices") if isinstance(gpu_data, dict) else None
        devices: list[GpuDeviceMetrics] = []
        if isinstance(raw_devices, list):
            for item in raw_devices:
                if not isinstance(item, dict):
                    continue
                devices.append(
                    GpuDeviceMetrics(
                        vendor="NVIDIA",
                        model=_string_or_none(item.get("name")),
                        total_vram_bytes=_int_or_none(item.get("memory_bytes")),
                        available_vram_bytes=_int_or_none(
                            item.get("memory_free_bytes")
                        ),
                        utilization_percent=_float_or_none(
                            item.get("utilization_percent")
                        ),
                    )
                )
        models = self.list_models()
        context_error: str | None = None
        try:
            context_response = self._client.post(
                f"{self._base_url}/api/show",
                json={"model": self.config.model},
            )
            context_response.raise_for_status()
            context_payload = context_response.json()
            if _context_length(context_payload) is None:
                context_error = "context_length_unavailable"
        except (httpx.HTTPError, ValueError) as error:
            context_payload = None
            context_error = type(error).__name__
        with self._lock:
            active_requests = int(self._active_request_id is not None)
        return RuntimeMetrics(
            latency_ms=(time.perf_counter() - started) * 1000,
            gpu_devices=tuple(devices),
            model_inventory=tuple(str(model["id"]) for model in models),
            max_context_tokens=_context_length(context_payload),
            concurrency_limit=1,
            active_requests=active_requests,
            capabilities=tuple(self.capabilities()),
            mock=False,
            inference_backend="ollama",
            source="local-nvidia-smi+ollama",
            context_error_classification=context_error,
        )

    def _chat_payload(self, prompt: str, *, stream: bool) -> dict[str, Any]:
        return {
            "model": self.config.model,
            "messages": [{"role": "user", "content": prompt}],
            "stream": stream,
            "options": {
                "num_predict": self.config.max_tokens,
                "temperature": self.config.temperature,
            },
        }

    def generate(self, prompt: str) -> str:
        result = "".join(self.stream_generate(prompt))
        if not result:
            self._last_execution_metadata.update(
                {
                    "completion_status": "error",
                    "error_classification": "empty_completion",
                }
            )
            raise ValueError("Ollama returned an empty completion")
        return result

    def stream_generate(
        self,
        prompt: str,
        *,
        timeout_seconds: float | None = None,
    ) -> Iterator[str]:
        request_id = uuid4().hex
        cancelled = threading.Event()
        with self._lock:
            if self._active_request_id is not None:
                raise RuntimeError("Ollama runtime already has an active request")
            self._active_request_id = request_id
            self._cancel_event = cancelled
        self._last_execution_metadata = {
            **self._last_execution_metadata,
            "request_id": request_id,
            "started_at": datetime.now(UTC).isoformat(),
            "ended_at": None,
            "completion_status": "running",
            "error_classification": None,
            "token_usage": None,
        }
        completed = False
        try:
            with self._client.stream(
                "POST",
                f"{self._base_url}/api/chat",
                json=self._chat_payload(prompt, stream=True),
                timeout=(
                    timeout_seconds
                    if timeout_seconds is not None
                    else self.config.timeout_seconds
                ),
            ) as response:
                with self._lock:
                    self._active_response = response
                response.raise_for_status()
                for line in response.iter_lines():
                    if cancelled.is_set():
                        raise RuntimeError("Ollama generation was cancelled")
                    if not line:
                        continue
                    try:
                        event = json.loads(line)
                    except json.JSONDecodeError as error:
                        raise RuntimeError("Ollama returned malformed NDJSON") from error
                    if not isinstance(event, dict):
                        raise RuntimeError("Ollama returned an invalid stream event")
                    if "error" in event:
                        raise RuntimeError("Ollama inference failed")
                    message = event.get("message", {})
                    if not isinstance(message, dict):
                        raise RuntimeError("Ollama returned an invalid message event")
                    content = message.get("content", "")
                    if content:
                        if not isinstance(content, str):
                            raise RuntimeError("Ollama returned invalid generated text")
                        yield content
                    if event.get("done") is True:
                        completed = True
                        token_usage = _token_usage(event)
                        self._last_execution_metadata.update(
                            {
                                "completion_status": "completed",
                                "token_usage": token_usage,
                            }
                        )
                if not completed:
                    raise RuntimeError("Ollama stream ended before completion")
        except httpx.HTTPError as error:
            status = "cancelled" if cancelled.is_set() else "error"
            self._last_execution_metadata.update(
                {
                    "completion_status": status,
                    "error_classification": (
                        "cancelled" if cancelled.is_set() else type(error).__name__
                    ),
                }
            )
            if cancelled.is_set():
                raise RuntimeError("Ollama generation was cancelled") from error
            raise
        except GeneratorExit:
            self._last_execution_metadata.update(
                {
                    "completion_status": "interrupted",
                    "error_classification": "stream_interrupted",
                }
            )
            raise
        except (RuntimeError, ValueError) as error:
            self._last_execution_metadata.update(
                {
                    "completion_status": (
                        "cancelled"
                        if cancelled.is_set()
                        else "error"
                    ),
                    "error_classification": (
                        "cancelled" if cancelled.is_set() else type(error).__name__
                    ),
                }
            )
            raise
        finally:
            with self._lock:
                if self._active_request_id == request_id:
                    self._active_request_id = None
                    self._active_response = None
                    self._cancel_event = None
            self._last_execution_metadata["ended_at"] = datetime.now(UTC).isoformat()

    def stream(self, prompt: str) -> Iterator[str]:
        return self.stream_generate(prompt)

    def cancel(self, request_id: str | None = None) -> bool:
        with self._lock:
            if (
                self._active_request_id is None
                or (request_id is not None and request_id != self._active_request_id)
                or self._cancel_event is None
            ):
                return False
            self._cancel_event.set()
            response = self._active_response
        if response is not None:
            response.close()
        return True

    def estimate_capability(self, task: str) -> dict[str, Any]:
        return {
            "model": self.config.model,
            "estimated_input_characters": len(task),
            "requires_model_judgement": True,
        }

    def generate_with_tools(
        self,
        prompt: str,
        tools: list[dict[str, Any]] | None = None,
        *,
        history: list[Message] | None = None,
    ) -> GenerationResult:
        messages = [
            {
                "role": message.role,
                "content": message.content,
                **(
                    {
                        "tool_calls": [
                            {
                                "function": {
                                    "name": call.name,
                                    "arguments": call.arguments,
                                }
                            }
                            for call in message.tool_calls
                        ]
                    }
                    if message.tool_calls
                    else {}
                ),
                **(
                    {"tool_call_id": message.tool_call_id}
                    if message.tool_call_id
                    else {}
                ),
            }
            for message in history or []
        ]
        messages.append({"role": "user", "content": prompt})
        body = self._chat_payload(prompt, stream=False)
        body["messages"] = messages
        if tools:
            body["tools"] = tools
        response = self._client.post(f"{self._base_url}/api/chat", json=body)
        response.raise_for_status()
        try:
            payload = response.json()
            message = payload["message"]
        except (KeyError, TypeError, ValueError) as error:
            raise ValueError("Ollama returned an invalid completion response") from error
        if not isinstance(message, dict):
            raise ValueError("Ollama returned an invalid completion response")
        content = message.get("content") or ""
        if not isinstance(content, str):
            raise ValueError("Ollama returned invalid generated text")
        tool_calls: list[ToolCall] = []
        raw_calls = message.get("tool_calls") or []
        if not isinstance(raw_calls, list):
            raise ValueError("Ollama returned invalid tool calls")
        for index, raw_call in enumerate(raw_calls):
            try:
                function = raw_call["function"]
                arguments = function.get("arguments", {})
                serialized_arguments = (
                    arguments
                    if isinstance(arguments, str)
                    else json.dumps(arguments, ensure_ascii=True)
                )
                tool_calls.append(
                    ToolCall(
                        id=str(raw_call.get("id") or f"ollama-tool-{index}"),
                        name=str(function["name"]),
                        arguments=serialized_arguments,
                    )
                )
            except (KeyError, TypeError, AttributeError) as error:
                raise ValueError("Ollama returned an invalid tool call") from error
        return GenerationResult(
            content=content,
            tool_calls=tuple(tool_calls),
            finish_reason="tool_calls" if tool_calls else "stop",
        )

    def shutdown(self) -> None:
        self.cancel()
        self._client.close()


def _string_or_none(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def _int_or_none(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _float_or_none(value: object) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    return None


def _token_usage(event: dict[str, Any]) -> dict[str, int] | None:
    prompt_tokens = _int_or_none(event.get("prompt_eval_count"))
    completion_tokens = _int_or_none(event.get("eval_count"))
    if prompt_tokens is None and completion_tokens is None:
        return None
    usage: dict[str, int] = {}
    if prompt_tokens is not None:
        usage["prompt_tokens"] = prompt_tokens
    if completion_tokens is not None:
        usage["completion_tokens"] = completion_tokens
    return usage


def _context_length(payload: object) -> int | None:
    if not isinstance(payload, dict):
        return None
    model_info = payload.get("model_info")
    if not isinstance(model_info, dict):
        return None
    for key, value in model_info.items():
        if isinstance(key, str) and key.endswith(".context_length"):
            context_length = _int_or_none(value)
            if context_length is not None and context_length > 0:
                return context_length
    return None
