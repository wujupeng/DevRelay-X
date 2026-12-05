import asyncio
import json
from uuid import uuid4

import httpx
import pytest

from windows_gpu_node.backends import (
    OLLAMA_BASE_URL,
    BackendCancelledError,
    BackendTimeoutError,
    BackendUnavailableError,
    MockBackend,
    ModelNotFoundError,
    RealOllamaBackend,
)
from windows_gpu_node.models import InferenceRequest

MODEL_ID = "qwen2.5-coder:3b"


def inference_request() -> InferenceRequest:
    return InferenceRequest(
        request_id=uuid4(),
        model=MODEL_ID,
        prompt="isolated prompt",
        max_tokens=16,
        timeout_seconds=5,
    )


def real_backend(handler) -> RealOllamaBackend:
    client = httpx.AsyncClient(
        base_url=OLLAMA_BASE_URL,
        transport=httpx.MockTransport(handler),
        trust_env=False,
    )
    return RealOllamaBackend(model_id=MODEL_ID, client=client)


def test_mock_backend_explicitly_marks_every_result_mock() -> None:
    async def run() -> None:
        backend = MockBackend(model_id="mock-only-v1")
        request = inference_request().model_copy(update={"model": "mock-only-v1"})
        result = await backend.generate(request)
        assert result.mock is True
        assert result.inference_backend == "mock"
        assert result.response.startswith("MOCK ONLY:")
        events = [event async for event in backend.stream_generate(request)]
        assert all(event.mock is True and event.inference_backend == "mock" for event in events)

    asyncio.run(run())


def test_real_ollama_contract_uses_loopback_and_marks_results_non_mock() -> None:
    calls: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": MODEL_ID}]})
        if request.url.path == "/api/show":
            return httpx.Response(
                200,
                json={"model_info": {"qwen2.context_length": 32768}},
            )
        body = json.loads(request.content)
        assert body["model"] == MODEL_ID
        assert body["stream"] is False
        return httpx.Response(
            200,
            json={
                "response": "isolated ollama result",
                "done": True,
                "done_reason": "stop",
                "prompt_eval_count": 12,
                "eval_count": 3,
            },
        )

    async def run() -> None:
        backend = real_backend(respond)
        result = await backend.generate(inference_request())
        assert result.response == "isolated ollama result"
        assert result.mock is False
        assert result.inference_backend == "ollama"
        assert result.usage == {"prompt_tokens": 12, "completion_tokens": 3}
        assert await backend.capabilities() == {
            "inference_backend": "ollama",
            "mock": False,
            "streaming": True,
            "ollama_endpoint": OLLAMA_BASE_URL,
            "max_context_tokens": 32768,
            "context_probe_error": None,
        }
        await backend.close()

    asyncio.run(run())
    assert all(request.url.host == "127.0.0.1" for request in calls)
    assert all(request.url.port == 11434 for request in calls)


def test_real_ollama_stream_translates_ndjson_to_delta_events() -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": MODEL_ID}]})
        payload = (
            json.dumps({"response": "A", "done": False})
            + "\n"
            + json.dumps(
                {
                    "response": "B",
                    "done": True,
                    "done_reason": "stop",
                    "prompt_eval_count": 6,
                    "eval_count": 2,
                }
            )
            + "\n"
        )
        return httpx.Response(200, content=payload)

    async def run() -> None:
        backend = real_backend(respond)
        events = [event async for event in backend.stream_generate(inference_request())]
        assert [event.delta for event in events if event.type == "token"] == ["A", "B"]
        completion = events[-1]
        assert completion.type == "completed"
        assert completion.mock is False
        assert completion.inference_backend == "ollama"
        assert completion.usage == {"prompt_tokens": 6, "completion_tokens": 2}
        await backend.close()

    asyncio.run(run())


def test_real_ollama_model_not_found_and_unavailable_are_explicit() -> None:
    def missing_model(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": []})
        raise AssertionError("inference must not run when model is absent")

    async def run() -> None:
        backend = real_backend(missing_model)
        with pytest.raises(ModelNotFoundError):
            await backend.generate(inference_request())
        await backend.close()

        def offline(_request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("isolated unavailable Ollama")

        backend = real_backend(offline)
        assert not await backend.health()
        with pytest.raises(BackendUnavailableError):
            await backend.list_models()
        await backend.close()

    asyncio.run(run())


def test_real_ollama_stream_timeout_is_classified_as_timeout() -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": MODEL_ID}]})
        raise httpx.ReadTimeout("isolated Ollama timeout")

    async def run() -> None:
        backend = real_backend(respond)
        with pytest.raises(BackendTimeoutError):
            _ = [event async for event in backend.stream_generate(inference_request())]
        await backend.close()

    asyncio.run(run())


def test_real_ollama_stream_can_be_cancelled() -> None:
    class SlowStream(httpx.AsyncByteStream):
        def __init__(self) -> None:
            self.release = asyncio.Event()

        async def __aiter__(self):
            yield b'{"response":"partial","done":false}\n'
            await self.release.wait()
            yield b'{"response":"","done":true}\n'

        async def aclose(self) -> None:
            return None

    stream = SlowStream()

    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": MODEL_ID}]})
        return httpx.Response(200, stream=stream)

    async def run() -> None:
        backend = real_backend(respond)
        request = inference_request()
        generator = backend.stream_generate(request)
        first = await anext(generator)
        assert first.delta == "partial"
        assert await backend.cancel(request.request_id)
        with pytest.raises(BackendCancelledError):
            await anext(generator)
        await generator.aclose()
        await backend.close()

    asyncio.run(run())
