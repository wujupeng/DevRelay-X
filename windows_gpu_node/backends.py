import asyncio
from collections.abc import AsyncIterator
from typing import Any, Protocol
from uuid import UUID

import httpx

from windows_gpu_node.config import NodeConfig
from windows_gpu_node.models import (
    ALLOWED_DONE_REASONS,
    InferenceEvent,
    InferenceRequest,
    InferenceResult,
)

OLLAMA_BASE_URL = "http://127.0.0.1:11434"


class BackendError(RuntimeError):
    error_classification = "backend_error"


class BackendUnavailableError(BackendError):
    error_classification = "backend_unavailable"


class BackendTimeoutError(BackendError):
    error_classification = "timeout"


class ModelNotFoundError(BackendError):
    error_classification = "model_not_found"


class BackendProtocolError(BackendError):
    error_classification = "invalid_backend_response"


class BackendCompletionError(BackendProtocolError):
    """The Ollama completion terminal frame was incomplete or not successful."""

    error_classification = "incomplete_completion"

    def __init__(self, message: str, *, classification: str | None = None) -> None:
        super().__init__(message)
        if classification is not None:
            self.error_classification = classification


class BackendCancelledError(BackendError):
    error_classification = "cancelled"


class InferenceBackend(Protocol):
    name: str
    mock: bool

    async def health(self) -> bool: ...

    async def capabilities(self) -> dict[str, Any]: ...

    async def list_models(self) -> list[dict[str, Any]]: ...

    async def generate(self, request: InferenceRequest) -> InferenceResult: ...

    def stream_generate(self, request: InferenceRequest) -> AsyncIterator[InferenceEvent]: ...

    async def cancel(self, request_id: UUID) -> bool: ...

    async def close(self) -> None: ...


class MockBackend:
    name = "mock"
    mock = True

    def __init__(self, *, model_id: str = "mock-only-v1", delay_seconds: float = 0) -> None:
        self.model_id = model_id
        self.delay_seconds = delay_seconds

    async def health(self) -> bool:
        return True

    async def capabilities(self) -> dict[str, Any]:
        return {"inference_backend": self.name, "mock": True, "streaming": True}

    async def list_models(self) -> list[dict[str, Any]]:
        return [{"id": self.model_id, "backend": self.name, "mock": True, "loaded": False}]

    async def generate(self, request: InferenceRequest) -> InferenceResult:
        if self.delay_seconds:
            await asyncio.sleep(self.delay_seconds)
        if request.model != self.model_id:
            raise ModelNotFoundError("configured mock model was not found")
        return InferenceResult(
            response="MOCK ONLY: simulated response; no model or GPU inference was performed.",
            usage=None,
            mock=True,
            inference_backend=self.name,
            done=True,
            done_reason=None,
            completion_status="completed",
        )

    async def stream_generate(
        self, request: InferenceRequest
    ) -> AsyncIterator[InferenceEvent]:
        result = await self.generate(request)
        yield InferenceEvent(
            type="token",
            delta=result.response,
            mock=True,
            inference_backend=self.name,
        )
        yield InferenceEvent(
            type="completed",
            usage=None,
            mock=True,
            inference_backend=self.name,
            done=True,
            done_reason=None,
            completion_status="completed",
        )

    async def cancel(self, request_id: UUID) -> bool:
        return False

    async def close(self) -> None:
        return None


class RealOllamaBackend:
    name = "ollama"
    mock = False

    def __init__(
        self,
        *,
        model_id: str = "qwen2.5-coder:3b",
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.model_id = model_id
        self._client = client or httpx.AsyncClient(
            base_url=OLLAMA_BASE_URL,
            timeout=httpx.Timeout(120),
            trust_env=False,
        )
        self._cancel_events: dict[UUID, asyncio.Event] = {}

    async def health(self) -> bool:
        try:
            response = await self._client.get("/api/tags")
        except httpx.HTTPError:
            return False
        return response.is_success

    async def capabilities(self) -> dict[str, Any]:
        context_length: int | None = None
        context_probe_error: str | None = None
        try:
            response = await self._client.post(
                "/api/show",
                json={"model": self.model_id},
            )
            response.raise_for_status()
            payload = response.json()
            context_length = _context_length(payload)
            if context_length is None:
                context_probe_error = "context_length_unavailable"
        except (httpx.HTTPError, ValueError) as error:
            context_probe_error = type(error).__name__
        return {
            "inference_backend": self.name,
            "mock": False,
            "streaming": True,
            "ollama_endpoint": OLLAMA_BASE_URL,
            "max_context_tokens": context_length,
            "context_probe_error": context_probe_error,
        }

    async def list_models(self) -> list[dict[str, Any]]:
        try:
            response = await self._client.get("/api/tags")
            response.raise_for_status()
            payload = response.json()
        except (httpx.HTTPError, ValueError) as error:
            raise BackendUnavailableError("Ollama model listing failed") from error
        models = payload.get("models") if isinstance(payload, dict) else None
        if not isinstance(models, list):
            raise BackendProtocolError("Ollama returned an invalid model list")
        return [
            {
                "id": item["name"],
                "backend": self.name,
                "mock": False,
                "loaded": None,
            }
            for item in models
            if isinstance(item, dict) and isinstance(item.get("name"), str)
        ]

    async def _ensure_model(self, model: str) -> None:
        if model != self.model_id:
            raise ModelNotFoundError("requested model is not configured for this node")
        if not any(item["id"] == model for item in await self.list_models()):
            raise ModelNotFoundError("configured Ollama model was not found")

    @staticmethod
    def _body(request: InferenceRequest, *, stream: bool) -> dict[str, Any]:
        body: dict[str, Any] = {
            "model": request.model,
            "prompt": request.prompt,
            "stream": stream,
            "options": {
                "num_predict": request.max_tokens,
                "temperature": request.temperature,
            },
        }
        if request.system_prompt:
            body["system"] = request.system_prompt
        if request.response_format is not None:
            body["format"] = request.response_format
        return body

    @staticmethod
    def _usage(payload: dict[str, Any]) -> dict[str, int] | None:
        prompt = payload.get("prompt_eval_count")
        completion = payload.get("eval_count")
        if (
            isinstance(prompt, int)
            and not isinstance(prompt, bool)
            and prompt >= 0
            and isinstance(completion, int)
            and not isinstance(completion, bool)
            and completion >= 0
        ):
            return {"prompt_tokens": prompt, "completion_tokens": completion}
        return None

    @staticmethod
    def _validated_done_reason(payload: dict[str, Any]) -> str:
        if payload.get("done") is not True:
            raise BackendCompletionError(
                "Ollama completion is missing done=true",
                classification="incomplete_stream",
            )
        done_reason = payload.get("done_reason")
        if not isinstance(done_reason, str) or not done_reason:
            raise BackendCompletionError(
                "Ollama completion is missing done_reason",
                classification="done_reason_missing",
            )
        if done_reason == "length":
            raise BackendCompletionError(
                "Ollama completion was truncated (done_reason=length)",
                classification="done_reason_length",
            )
        if done_reason not in ALLOWED_DONE_REASONS:
            raise BackendCompletionError(
                f"Ollama completion has unsupported done_reason {done_reason!r}",
                classification="done_reason_unknown",
            )
        return done_reason

    async def generate(self, request: InferenceRequest) -> InferenceResult:
        await self._ensure_model(request.model)
        try:
            response = await self._client.post(
                "/api/generate",
                json=self._body(request, stream=False),
                timeout=request.timeout_seconds,
            )
            response.raise_for_status()
            payload = response.json()
        except httpx.HTTPStatusError as error:
            if error.response.status_code == 404:
                raise ModelNotFoundError("configured Ollama model was not found") from error
            raise BackendUnavailableError("Ollama inference request failed") from error
        except httpx.TimeoutException as error:
            raise BackendTimeoutError("Ollama inference request timed out") from error
        except httpx.HTTPError as error:
            raise BackendUnavailableError("Ollama inference request failed") from error
        except ValueError as error:
            raise BackendProtocolError("Ollama returned invalid JSON") from error
        if not isinstance(payload, dict):
            raise BackendProtocolError("Ollama returned an invalid inference result")
        if payload.get("error"):
            raise ModelNotFoundError("Ollama rejected the configured model")
        if not isinstance(payload.get("response"), str):
            raise BackendProtocolError("Ollama returned an invalid inference result")
        done_reason = self._validated_done_reason(payload)
        return InferenceResult(
            response=payload["response"],
            usage=self._usage(payload),
            mock=False,
            inference_backend=self.name,
            done=True,
            done_reason=done_reason,
            completion_status="completed",
        )

    async def stream_generate(
        self, request: InferenceRequest
    ) -> AsyncIterator[InferenceEvent]:
        await self._ensure_model(request.model)
        cancelled = asyncio.Event()
        self._cancel_events[request.request_id] = cancelled
        completed = False
        try:
            async with self._client.stream(
                "POST",
                "/api/generate",
                json=self._body(request, stream=True),
                timeout=request.timeout_seconds,
            ) as response:
                response.raise_for_status()
                lines = response.aiter_lines().__aiter__()

                async def read_next_line() -> str:
                    return await lines.__anext__()

                while True:
                    next_line: asyncio.Task[str] = asyncio.create_task(read_next_line())
                    cancel_wait = asyncio.create_task(cancelled.wait())
                    done, pending = await asyncio.wait(
                        {next_line, cancel_wait},
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                    for task in pending:
                        task.cancel()
                    if pending:
                        await asyncio.gather(*pending, return_exceptions=True)
                    if cancel_wait in done and cancelled.is_set():
                        next_line.cancel()
                        await asyncio.gather(next_line, return_exceptions=True)
                        raise BackendCancelledError("Ollama streaming request was cancelled")
                    cancel_wait.cancel()
                    await asyncio.gather(cancel_wait, return_exceptions=True)
                    try:
                        line = next_line.result()
                    except StopAsyncIteration:
                        break
                    if not line:
                        continue
                    try:
                        payload = httpx.Response(200, text=line).json()
                    except ValueError as error:
                        raise BackendProtocolError(
                            "Ollama returned a malformed stream event"
                        ) from error
                    if not isinstance(payload, dict):
                        raise BackendProtocolError("Ollama returned a malformed stream event")
                    if payload.get("error"):
                        raise ModelNotFoundError("Ollama rejected the configured model")
                    delta = payload.get("response", "")
                    if not isinstance(delta, str):
                        raise BackendProtocolError("Ollama returned an invalid token event")
                    if delta:
                        yield InferenceEvent(
                            type="token",
                            delta=delta,
                            mock=False,
                            inference_backend=self.name,
                        )
                    if payload.get("done") is True:
                        done_reason = self._validated_done_reason(payload)
                        completed = True
                        yield InferenceEvent(
                            type="completed",
                            usage=self._usage(payload),
                            mock=False,
                            inference_backend=self.name,
                            done=True,
                            done_reason=done_reason,
                            completion_status="completed",
                        )
                        break
            if not completed:
                raise BackendCompletionError(
                    "Ollama stream ended before completion",
                    classification="incomplete_stream",
                )
        except httpx.HTTPStatusError as error:
            if error.response.status_code == 404:
                raise ModelNotFoundError("configured Ollama model was not found") from error
            raise BackendUnavailableError("Ollama streaming request failed") from error
        except httpx.TimeoutException as error:
            raise BackendTimeoutError("Ollama streaming request timed out") from error
        except httpx.HTTPError as error:
            raise BackendUnavailableError("Ollama streaming request failed") from error
        finally:
            self._cancel_events.pop(request.request_id, None)

    async def cancel(self, request_id: UUID) -> bool:
        event = self._cancel_events.get(request_id)
        if event is None:
            return False
        event.set()
        return True

    async def close(self) -> None:
        await self._client.aclose()


def create_backend(config: NodeConfig) -> InferenceBackend:
    if config.inference_backend == "ollama":
        return RealOllamaBackend(model_id=config.ollama_model_id)
    return MockBackend(
        model_id=config.mock_model_id,
        delay_seconds=config.mock_delay_seconds,
    )


def _context_length(payload: object) -> int | None:
    if not isinstance(payload, dict):
        return None
    model_info = payload.get("model_info")
    if not isinstance(model_info, dict):
        return None
    for key, value in model_info.items():
        if (
            isinstance(key, str)
            and key.endswith(".context_length")
            and isinstance(value, int)
            and not isinstance(value, bool)
            and value > 0
        ):
            return value
    return None