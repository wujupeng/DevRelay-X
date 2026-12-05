"""D1: control API wiring to RuntimeFactory / remote GPU runtime.

These tests never touch a real GPU node: the runtime is either a fake object or
built from a temporary config whose CA bundle is a placeholder. They verify that
the API delegates to ``connect()`` / ``generate()``, fails closed on missing
credentials/CA/wrong token, never silently falls back to a mock, keeps mock and
real runtime identities distinct, and never echoes secrets.
"""

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from drx import api
from drx.api import app as api_app


class FakeRuntime:
    def __init__(self) -> None:
        self.calls: list[str] = []
        self.generate_prompts: list[str] = []

    def identify(self) -> dict[str, Any]:
        return {"type": "remote_gpu", "model": "qwen2.5-coder:3b", "mock": None}

    def list_models(self) -> list[dict[str, Any]]:
        return [{"id": "qwen2.5-coder:3b", "mock": False}]

    def connect(self) -> dict[str, Any]:
        self.calls.append("connect")
        return {
            "node_id": "Node-002",
            "status": "ok",
            "protocol_version": 2,
            "inference_backend": "ollama",
        }

    def get_runtime_details(self) -> dict[str, Any]:
        self.calls.append("details")
        return {"node_id": "Node-002", "mock": False, "backend": "ollama"}

    def generate(self, prompt: str) -> str:
        self.calls.append("generate")
        self.generate_prompts.append(prompt)
        return "hello from fake backend"

    def health_check(self) -> bool:
        self.calls.append("health_check")
        return True


@pytest.fixture(autouse=True)
def _clear_runtime() -> Iterator[None]:
    api.reset_runtime()
    yield
    runtime = api._runtime
    shutdown = getattr(runtime, "shutdown", None)
    if callable(shutdown):
        shutdown()
    api.reset_runtime()


def _client() -> TestClient:
    return TestClient(api_app)


def _write_valid_config(tmp_path: Path) -> Path:
    ca = tmp_path / "trusted-ca.pem"
    ca.write_text("test-only CA placeholder", encoding="utf-8")
    path = tmp_path / "runtime.yaml"
    path.write_text(
        "type: remote_gpu\n"
        "mode: remote_gpu\n"
        "endpoint: https://192.168.2.2:8765\n"
        "model: qwen2.5-coder:3b\n"
        f"ca_bundle_file: {ca}\n"
        "token_env_var: DRX_TEST_REMOTE_TOKEN\n"
        "expected_node_id: Node-002\n",
        encoding="utf-8",
    )
    return path


def test_health_endpoint_calls_runtime_connect() -> None:
    fake = FakeRuntime()
    api._runtime = fake
    response = _client().get("/api/v1/runtime/health")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"
    assert "connect" in fake.calls


def test_generate_endpoint_calls_runtime_generate() -> None:
    fake = FakeRuntime()
    api._runtime = fake
    response = _client().post("/api/v1/generate", json={"prompt": "write a test"})
    assert response.status_code == 200
    assert response.json()["content"] == "hello from fake backend"
    assert fake.generate_prompts == ["write a test"]


def test_identify_reports_runtime_identity_and_details() -> None:
    fake = FakeRuntime()
    api._runtime = fake
    response = _client().get("/api/v1/runtime/identify")
    assert response.status_code == 200
    body = response.json()
    assert body["runtime"]["type"] == "remote_gpu"
    assert body["runtime"]["mock"] is None
    assert body["details"]["mock"] is False
    assert body["details"]["backend"] == "ollama"


def test_real_runtime_identity_is_not_marked_mock() -> None:
    fake = FakeRuntime()
    api._runtime = fake
    body = _client().get("/api/v1/runtime/identify").json()
    assert body["runtime"]["mock"] is None
    assert body["details"]["mock"] is False


def test_mock_runtime_identity_is_not_masqueraded_as_real() -> None:
    class MockRuntime(FakeRuntime):
        def identify(self) -> dict[str, Any]:
            return {"type": "remote_gpu", "model": "mock-only-v1", "mock": True}

        def get_runtime_details(self) -> dict[str, Any]:
            return {"node_id": "mock-node", "mock": True, "backend": "mock"}

    api._runtime = MockRuntime()
    body = _client().get("/api/v1/runtime/identify").json()
    assert body["runtime"]["mock"] is True
    assert body["details"]["mock"] is True
    assert body["details"]["backend"] == "mock"


def test_missing_ca_bundle_is_rejected(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    path = tmp_path / "runtime.yaml"
    path.write_text(
        "type: remote_gpu\n"
        "mode: remote_gpu\n"
        "endpoint: https://192.168.2.2:8765\n"
        "model: qwen2.5-coder:3b\n"
        f"ca_bundle_file: {tmp_path / 'missing.pem'}\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("DRX_API_RUNTIME_CONFIG", str(path))
    response = _client().get("/api/v1/runtime/health")
    assert response.status_code == 503
    assert response.json()["detail"] == "runtime unavailable"


def test_missing_token_fails_closed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    path = _write_valid_config(tmp_path)
    monkeypatch.setenv("DRX_API_RUNTIME_CONFIG", str(path))
    monkeypatch.delenv("DRX_TEST_REMOTE_TOKEN", raising=False)
    response = _client().get("/api/v1/runtime/health")
    assert response.status_code == 503
    assert response.json()["detail"] == "runtime unavailable"


def test_no_silent_mock_fallback_on_short_token(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    path = _write_valid_config(tmp_path)
    monkeypatch.setenv("DRX_API_RUNTIME_CONFIG", str(path))
    monkeypatch.setenv("DRX_TEST_REMOTE_TOKEN", "too-short")
    response = _client().get("/api/v1/runtime/identify")
    assert response.status_code == 503
    assert "mock" not in response.text.lower()


def test_wrong_token_is_rejected_via_real_factory(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    path = _write_valid_config(tmp_path)
    monkeypatch.setenv("DRX_API_RUNTIME_CONFIG", str(path))
    monkeypatch.setenv("DRX_TEST_REMOTE_TOKEN", "wrong-" + "x" * 40)
    client = _client()  # build before patching httpx.Client
    real_client = httpx.Client

    def handler(request: httpx.Request) -> httpx.Response:
        if request.headers.get("authorization") != "Bearer expected-token":
            return httpx.Response(401, json={"error": "unauthorized"})
        return httpx.Response(200, json={"node_id": "Node-002", "status": "ok"})

    def mock_client(**kwargs: Any) -> httpx.Client:
        return real_client(
            transport=httpx.MockTransport(handler),
            timeout=kwargs["timeout"],
            trust_env=False,
        )

    monkeypatch.setattr("drx.runtime.remote_gpu.httpx.Client", mock_client)
    response = client.get("/api/v1/runtime/health")
    assert response.status_code == 502
    assert "runtime health failed" in response.json()["detail"]
    assert "wrong-" not in response.text


def test_generate_error_is_redacted() -> None:
    class ExplodingRuntime(FakeRuntime):
        def generate(self, prompt: str) -> str:
            raise RuntimeError("secret-token-abc should never leak")

    api._runtime = ExplodingRuntime()
    response = _client().post("/api/v1/generate", json={"prompt": "x"})
    assert response.status_code == 502
    assert "secret-token-abc" not in response.text
    assert "generation failed" in response.json()["detail"]


def test_health_error_returns_502_and_redacts() -> None:
    class UnhealthyRuntime(FakeRuntime):
        def connect(self) -> dict[str, Any]:
            raise RuntimeError("boom token=secret-value")

    api._runtime = UnhealthyRuntime()
    response = _client().get("/api/v1/runtime/health")
    assert response.status_code == 502
    assert "secret-value" not in response.text
    assert "runtime health failed" in response.json()["detail"]


def test_loads_agent_style_runtime_block(tmp_path: Path) -> None:
    ca = tmp_path / "trusted-ca.pem"
    ca.write_text("test-only CA placeholder", encoding="utf-8")
    path = tmp_path / "remote.yaml"
    path.write_text(
        "agent:\n"
        "  id: remote-gpu-agent\n"
        "  name: A400 Remote Coding Agent\n"
        "runtime:\n"
        "  type: remote_gpu\n"
        "  endpoint: https://192.168.2.2:8765\n"
        f"  ca_bundle_file: {ca}\n"
        "  token_env_var: DRX_TEST_REMOTE_TOKEN\n"
        "  expected_node_id: Node-002\n"
        "  model_id: qwen2.5-coder:3b\n",
        encoding="utf-8",
    )
    config = api.load_runtime_config(path)
    assert config.type == "remote_gpu"
    assert config.model == "qwen2.5-coder:3b"
    assert config.endpoint == "https://192.168.2.2:8765"

def test_model_match_is_reported() -> None:
    api._runtime = FakeRuntime()
    body = _client().get("/api/v1/runtime/models").json()
    assert body["consistent"] is True
    assert body["configured"] == "qwen2.5-coder:3b"
    assert "qwen2.5-coder:3b" in body["available"]


def test_model_mismatch_fails_closed() -> None:
    class WrongModelRuntime(FakeRuntime):
        def list_models(self) -> list[dict[str, Any]]:
            return [{"id": "qwen2.5-coder:1.5b", "mock": False}]

    runtime = WrongModelRuntime()
    api._runtime = runtime
    response = _client().get("/api/v1/runtime/health")
    assert response.status_code == 409
    assert runtime.identify()["model"] == "qwen2.5-coder:3b"  # never switched
    assert _client().get("/api/v1/runtime/models").status_code == 409


def test_model_missing_on_remote_fails_closed() -> None:
    class EmptyModelRuntime(FakeRuntime):
        def list_models(self) -> list[dict[str, Any]]:
            return []

    api._runtime = EmptyModelRuntime()
    assert _client().get("/api/v1/runtime/models").status_code == 409


def test_model_inventory_error_fails_closed() -> None:
    class BrokenModelRuntime(FakeRuntime):
        def list_models(self) -> list[dict[str, Any]]:
            raise RuntimeError("inventory down token=secret")

    api._runtime = BrokenModelRuntime()
    response = _client().get("/api/v1/runtime/health")
    assert response.status_code == 502
    assert "secret" not in response.text


def test_generate_blocks_on_model_mismatch() -> None:
    class WrongModelRuntime(FakeRuntime):
        def list_models(self) -> list[dict[str, Any]]:
            return [{"id": "qwen2.5-coder:1.5b", "mock": False}]

    api._runtime = WrongModelRuntime()
    response = _client().post("/api/v1/generate", json={"prompt": "x"})
    assert response.status_code == 409
    assert "content" not in response.json()