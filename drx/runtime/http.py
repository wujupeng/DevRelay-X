from collections.abc import Iterator
from typing import Any
from urllib.parse import urlsplit

import httpx

from drx.runtime.config import RuntimeConfig
from drx.runtime.types import GenerationResult, Message, RuntimeMetrics, ToolCall


class LocalHTTPRuntime:
    """Adapter for local runtimes exposing a configurable chat-completion endpoint."""

    def __init__(self, config: RuntimeConfig) -> None:
        self.config = config
        self._client = httpx.Client(
            timeout=config.timeout_seconds,
            trust_env=False,
        )

    def identify(self) -> dict[str, Any]:
        identity = {
            "type": self.config.type,
            "model": self.config.model,
            "endpoint": self.config.endpoint,
            "mock": None,
            "backend": "http_compatible",
            "transport": urlsplit(self.config.endpoint).scheme,
            "stream": "sse",
        }
        if self.config.node_id is not None:
            identity["node_id"] = self.config.node_id
        return identity

    def capabilities(self) -> list[str]:
        return ["text-generation", "streaming", "function-calling"]

    def health_check(self) -> bool:
        endpoint = urlsplit(self.config.endpoint)
        try:
            response = self._client.get(f"{endpoint.scheme}://{endpoint.netloc}/")
        except httpx.HTTPError:
            return False
        return response.status_code < 500

    def list_models(self) -> list[dict[str, Any]]:
        return [{"id": self.config.model, "source": "configured"}]

    def metrics(self) -> RuntimeMetrics:
        return RuntimeMetrics(
            model_inventory=(self.config.model,),
            capabilities=tuple(self.capabilities()),
            source="configured-runtime",
        )

    def _request_body(
        self,
        prompt: str,
        *,
        stream: bool = False,
        tools: list[dict[str, Any]] | None = None,
        history: list[Message] | None = None,
    ) -> dict[str, Any]:
        messages: list[dict[str, Any]] = []
        if history:
            for msg in history:
                entry: dict[str, Any] = {"role": msg.role, "content": msg.content}
                if msg.tool_calls:
                    entry["tool_calls"] = [
                        {
                            "id": tc.id,
                            "type": "function",
                            "function": {"name": tc.name, "arguments": tc.arguments},
                        }
                        for tc in msg.tool_calls
                    ]
                if msg.tool_call_id:
                    entry["tool_call_id"] = msg.tool_call_id
                messages.append(entry)
        messages.append({"role": "user", "content": prompt})
        body: dict[str, Any] = {
            "model": self.config.model,
            "messages": messages,
            "temperature": self.config.temperature,
            "max_tokens": self.config.max_tokens,
            "stream": stream,
        }
        body["options"] = {"num_ctx": 8192}
        if tools:
            body["tools"] = tools
        return body

    def generate(self, prompt: str) -> str:
        response = self._client.post(
            self.config.endpoint, json=self._request_body(prompt)
        )
        response.raise_for_status()
        payload = response.json()
        try:
            content = payload["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as error:
            raise ValueError("runtime returned an invalid completion response") from error
        if not isinstance(content, str) or not content:
            raise ValueError("runtime returned an empty completion")
        return content

    def generate_with_tools(
        self,
        prompt: str,
        tools: list[dict[str, Any]] | None = None,
        *,
        history: list[Message] | None = None,
    ) -> GenerationResult:
        if not tools:
            return GenerationResult(content=self.generate(prompt))
        response = self._client.post(
            self.config.endpoint,
            json=self._request_body(prompt, tools=tools, history=history),
        )
        response.raise_for_status()
        payload = response.json()
        try:
            choice = payload["choices"][0]
            message = choice["message"]
            content = message.get("content") or ""
            finish_reason = choice.get("finish_reason", "stop")
            raw_tool_calls = message.get("tool_calls") or []
        except (KeyError, IndexError, TypeError) as error:
            raise ValueError("runtime returned an invalid completion response") from error
        tool_calls: list[ToolCall] = []
        for raw in raw_tool_calls:
            try:
                func = raw["function"]
                tool_calls.append(
                    ToolCall(
                        id=raw.get("id", ""),
                        name=func.get("name", ""),
                        arguments=func.get("arguments", ""),
                    )
                )
            except (KeyError, TypeError):
                continue
        return GenerationResult(
            content=content,
            tool_calls=tuple(tool_calls),
            finish_reason=finish_reason,
        )

    def stream_generate(
        self,
        prompt: str,
        *,
        timeout_seconds: float | None = None,
    ) -> Iterator[str]:
        with self._client.stream(
            "POST",
            self.config.endpoint,
            json=self._request_body(prompt, stream=True),
            timeout=(
                timeout_seconds
                if timeout_seconds is not None
                else self.config.timeout_seconds
            ),
        ) as response:
            response.raise_for_status()
            for line in response.iter_lines():
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    return
                try:
                    chunk = httpx.Response(200, text=data).json()
                    text = chunk["choices"][0]["delta"].get("content", "")
                except (KeyError, IndexError, TypeError, ValueError) as error:
                    raise ValueError("runtime returned an invalid stream chunk") from error
                if text:
                    yield str(text)

    def stream(self, prompt: str) -> Iterator[str]:
        return self.stream_generate(prompt)

    def cancel(self, request_id: str | None = None) -> bool:
        return False

    def estimate_capability(self, task: str) -> dict[str, Any]:
        return {
            "model": self.config.model,
            "estimated_input_characters": len(task),
            "requires_model_judgement": True,
        }

    def shutdown(self) -> None:
        self._client.close()
