import json
from collections.abc import Iterator
from typing import Any

import httpx
import pytest

from drx.runtime.config import RuntimeConfig
from drx.runtime.local_ollama import LocalOllamaRuntimeAdapter


class EventStream(httpx.SyncByteStream):
    def __init__(self, events: list[dict[str, Any] | str]) -> None:
        self.events = events

    def __iter__(self) -> Iterator[bytes]:
        for event in self.events:
            encoded = event if isinstance(event, str) else json.dumps(event)
            yield (encoded + "\n").encode()


def _runtime(
    handler: httpx.MockTransport,
) -> LocalOllamaRuntimeAdapter:
    config = RuntimeConfig(
        type="local_gpu",
        node_id="test-local-gpu",
        endpoint="http://127.0.0.1:11434",
        model="qwen2.5-coder:3b",
    )
    return LocalOllamaRuntimeAdapter(
        config,
        hardware_probe=lambda: {
            "gpu": {
                "devices": [
                    {
                        "name": "NVIDIA GeForce GTX",
                        "memory_bytes": 6 * 1024**3,
                        "memory_free_bytes": 5 * 1024**3,
                        "utilization_percent": 23,
                    }
                ]
            }
        },
        transport=handler,
    )


def test_local_ollama_generates_streams_and_reports_hardware_metrics() -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "127.0.0.1"
        assert request.url.port == 11434
        if request.url.path == "/api/tags":
            return httpx.Response(
                200,
                json={"models": [{"name": "qwen2.5-coder:3b"}]},
            )
        if request.url.path == "/api/show":
            return httpx.Response(
                200,
                json={"model_info": {"qwen2.context_length": 32768}},
            )
        assert request.url.path == "/api/chat"
        return httpx.Response(
            200,
            stream=EventStream(
                [
                    {"message": {"content": "hello "}, "done": False},
                    {
                        "message": {"content": "world"},
                        "done": True,
                        "prompt_eval_count": 3,
                        "eval_count": 2,
                    },
                ]
            ),
        )

    runtime = _runtime(httpx.MockTransport(respond))
    try:
        assert runtime.health_check()
        assert runtime.generate("write a greeting") == "hello world"
        assert runtime.identify()["mock"] is False
        assert runtime.last_execution_metadata["completion_status"] == "completed"
        assert runtime.last_execution_metadata["token_usage"] == {
            "prompt_tokens": 3,
            "completion_tokens": 2,
        }
        metrics = runtime.metrics()
        assert metrics.inference_backend == "ollama"
        assert metrics.mock is False
        assert metrics.model_inventory == ("qwen2.5-coder:3b",)
        assert metrics.max_context_tokens == 32768
        assert metrics.gpu_devices[0].model == "NVIDIA GeForce GTX"
        assert metrics.gpu_devices[0].available_vram_bytes == 5 * 1024**3
        assert metrics.gpu_devices[0].utilization_percent == 23
    finally:
        runtime.shutdown()


def test_local_ollama_rejects_malformed_and_incomplete_streams() -> None:
    for stream_events, expected_message in (
        (["{invalid"], "malformed NDJSON"),
        ([{"message": {"content": "partial"}, "done": False}], "ended before completion"),
    ):
        def respond(
            _request: httpx.Request,
            events: list[dict[str, Any] | str] = stream_events,
        ) -> httpx.Response:
            return httpx.Response(200, stream=EventStream(events))

        runtime = _runtime(httpx.MockTransport(respond))
        try:
            with pytest.raises(RuntimeError, match=expected_message):
                runtime.generate("test")
            assert runtime.last_execution_metadata["completion_status"] == "error"
        finally:
            runtime.shutdown()


def test_local_ollama_cancellation_is_explicit() -> None:
    runtime = _runtime(
        httpx.MockTransport(
            lambda request: httpx.Response(
                200,
                stream=EventStream(
                    [
                        {"message": {"content": "partial"}, "done": False},
                        {"message": {"content": "ignored"}, "done": True},
                    ]
                ),
            )
        )
    )
    try:
        stream = runtime.stream_generate("test")
        assert next(stream) == "partial"
        assert runtime.cancel()
        with pytest.raises(RuntimeError, match="cancelled"):
            next(stream)
        assert runtime.last_execution_metadata["completion_status"] == "cancelled"
    finally:
        runtime.shutdown()


def test_local_gpu_config_cannot_target_non_loopback_or_other_ports() -> None:
    with pytest.raises(ValueError, match="loopback"):
        RuntimeConfig(
            type="local_gpu",
            endpoint="http://192.168.2.2:11434",
            model="qwen2.5-coder:3b",
        )
    with pytest.raises(ValueError, match="port 11434"):
        RuntimeConfig(
            type="local_gpu",
            endpoint="http://127.0.0.1:8765",
            model="qwen2.5-coder:3b",
        )
