from collections.abc import Iterator
from typing import Any, Protocol

from drx.runtime.types import GenerationResult, Message, ToolSchema


class ModelRuntime(Protocol):
    def identify(self) -> dict[str, str]: ...

    def capabilities(self) -> list[str]: ...

    def health_check(self) -> bool: ...

    def generate(self, prompt: str) -> str: ...

    def stream(self, prompt: str) -> Iterator[str]: ...

    def estimate_capability(self, task: str) -> dict[str, Any]: ...

    def shutdown(self) -> None: ...

    def generate_with_tools(
        self,
        prompt: str,
        tools: list[dict] | None = None,
        *,
        history: list[Message] | None = None,
    ) -> GenerationResult: ...

