from drx.runtime.remote_gpu import RemoteGpuRuntimeAdapter

SCHEMA = {"type": "object", "properties": {"x": {"type": "string"}}}


def test_legacy_inference_body_shape_is_unchanged() -> None:
    body = RemoteGpuRuntimeAdapter._inference_request_body(
        "prompt",
        request_id="rid",
        model_id="qwen2.5-coder:3b",
        timeout_seconds=60,
        max_tokens=16,
        temperature=0.1,
    )
    assert body == {
        "request_id": "rid",
        "model": "qwen2.5-coder:3b",
        "prompt": "prompt",
        "max_tokens": 16,
        "temperature": 0.1,
        "timeout_seconds": 60,
    }


def test_structured_inference_body_includes_response_format() -> None:
    body = RemoteGpuRuntimeAdapter._inference_request_body(
        "prompt",
        request_id="rid",
        model_id="qwen2.5-coder:3b",
        timeout_seconds=60,
        max_tokens=16,
        temperature=0.1,
        response_format=SCHEMA,
    )
    assert body["response_format"] == SCHEMA


def test_generate_structured_delegates_to_stream_with_schema() -> None:
    adapter = RemoteGpuRuntimeAdapter.__new__(RemoteGpuRuntimeAdapter)
    captured: dict[str, object] = {}

    def fake_stream(
        prompt: str,
        *,
        timeout_seconds: float | None = None,
        response_format: dict[str, object] | str | None = None,
    ) -> object:
        captured.update(
            {
                "prompt": prompt,
                "timeout_seconds": timeout_seconds,
                "response_format": response_format,
            }
        )
        return iter(["a", "b"])

    adapter._stream_generate = fake_stream  # type: ignore[method-assign]
    assert adapter.generate_structured("p", SCHEMA, timeout_seconds=5) == "ab"
    assert captured == {
        "prompt": "p",
        "timeout_seconds": 5,
        "response_format": SCHEMA,
    }