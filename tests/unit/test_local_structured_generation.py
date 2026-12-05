import pytest

from drx.agent.local import LocalCodingAgent

SCHEMA = {"type": "object"}


class _Runtime:
    def __init__(self, *, type_name: str = "test-runtime", structured: bool = False) -> None:
        self.type_name = type_name
        self.calls: list[tuple[object, ...]] = []
        if structured:
            self.generate_structured = self._structured

    def identify(self) -> dict[str, str]:
        return {"type": self.type_name}

    def generate(self, prompt: str) -> str:
        self.calls.append(("generate", prompt))
        return "plain"

    def _structured(self, prompt: str, response_format: object) -> str:
        self.calls.append(("structured", prompt, response_format))
        return "structured"


def test_no_response_format_uses_plain_generate() -> None:
    runtime = _Runtime()
    assert LocalCodingAgent._generate_once(runtime, "p", None) == "plain"
    assert runtime.calls == [("generate", "p")]


def test_schema_uses_structured_method_when_supported() -> None:
    runtime = _Runtime(structured=True)
    assert LocalCodingAgent._generate_once(runtime, "p", SCHEMA) == "structured"
    assert runtime.calls == [("structured", "p", SCHEMA)]


def test_remote_runtime_without_structured_support_fails_closed() -> None:
    runtime = _Runtime(type_name="remote_gpu")
    with pytest.raises(RuntimeError, match="does not support structured output"):
        LocalCodingAgent._generate_once(runtime, "p", SCHEMA)


def test_non_remote_runtime_without_support_keeps_legacy_behavior() -> None:
    runtime = _Runtime(type_name="test-runtime")
    assert LocalCodingAgent._generate_once(runtime, "p", SCHEMA) == "plain"
    assert runtime.calls == [("generate", "p")]