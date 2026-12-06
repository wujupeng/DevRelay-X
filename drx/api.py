"""DevRelay-X control API.

Exposes the configured model runtime through a thin, fail-closed layer built on
``RuntimeFactory``. The runtime is never silently downgraded to a mock and the
configured model is never silently switched: missing configuration, a missing CA
bundle, missing/invalid bearer credentials, an unreachable model inventory, or a
configured model absent from the node all fail closed. Runtime/protocol errors
surface as HTTP 502 and never echo tokens, keys, or certificate material.
"""

import os
from pathlib import Path
from typing import Any

import yaml
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

from drx import __version__
from drx.api_events import register_event_routes
from drx.runtime.config import RuntimeConfig
from drx.runtime.factory import RuntimeFactory, RuntimeUnavailableError
from drx.runtime.interface import ModelRuntime

app = FastAPI(title="DevRelay-X", version=__version__)
register_event_routes(app)

_RUNTIME_ENV = "DRX_API_RUNTIME_CONFIG"

_runtime: ModelRuntime | None = None


class GenerateRequest(BaseModel):
    prompt: str


class ModelConsistencyError(RuntimeError):
    """Configured model cannot be reconciled with the node's model inventory."""

    def __init__(self, message: str, *, kind: str = "mismatch") -> None:
        super().__init__(message)
        self.kind = kind


def _remote_to_runtime(remote: dict[str, Any]) -> RuntimeConfig:
    """Map a remote-GPU shaped mapping (``model_id``) to a ``RuntimeConfig``."""
    return RuntimeConfig(
        type="remote_gpu",
        mode="remote_gpu",
        endpoint=str(remote["endpoint"]),
        model=str(remote["model_id"]),
        ca_bundle_file=remote["ca_bundle_file"],
        token_env_var=str(remote.get("token_env_var", "DRX_REMOTE_GPU_TOKEN")),
        expected_node_id=str(remote.get("expected_node_id", "Node-002")),
        timeout_seconds=float(remote.get("job_timeout_seconds", 120)),
        max_tokens=int(remote.get("max_tokens", 4096)),
        temperature=float(remote.get("temperature", 0.1)),
    )


def _coerce_runtime_config(content: dict[str, Any]) -> RuntimeConfig:
    """Accept a top-level ``RuntimeConfig``, an agent-style ``runtime:`` block,
    or a bare remote-GPU-node shaped mapping."""
    if "type" in content:
        return RuntimeConfig.model_validate(content)
    nested = content.get("runtime")
    if isinstance(nested, dict):
        if nested.get("type") not in (None, "remote_gpu"):
            raise RuntimeUnavailableError("only remote_gpu runtime is supported")
        return _remote_to_runtime(nested)
    if "endpoint" in content and "ca_bundle_file" in content:
        return _remote_to_runtime(content)
    raise RuntimeUnavailableError("runtime config is missing a recognized schema")


def load_runtime_config(path: str | Path) -> RuntimeConfig:
    config_path = Path(path)
    try:
        content = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    except OSError as error:
        raise RuntimeUnavailableError("runtime config could not be read") from error
    if not isinstance(content, dict):
        raise RuntimeUnavailableError("runtime config must be a mapping")
    return _coerce_runtime_config(content)


def get_runtime() -> ModelRuntime:
    global _runtime
    if _runtime is not None:
        return _runtime
    raw_path = os.environ.get(_RUNTIME_ENV, "").strip()
    if not raw_path:
        raise HTTPException(status_code=503, detail="runtime unavailable")
    try:
        config = load_runtime_config(raw_path)
        _runtime = RuntimeFactory.create(config)
    except (RuntimeUnavailableError, ValueError, OSError) as error:
        raise HTTPException(status_code=503, detail="runtime unavailable") from error
    return _runtime


def reset_runtime() -> None:
    """Clear the cached runtime (used by tests and explicit reloads)."""
    global _runtime
    _runtime = None


def _configured_model(runtime: ModelRuntime) -> str:
    identity = runtime.identify()
    model = identity.get("model") if isinstance(identity, dict) else None
    if isinstance(model, str) and model.strip():
        return model.strip()
    config = getattr(runtime, "config", None)
    for attribute in ("model_id", "model"):
        value = getattr(config, attribute, None)
        if isinstance(value, str) and value.strip():
            return value.strip()
    raise ModelConsistencyError("runtime has no configured model", kind="unavailable")


def check_model_consistency(runtime: ModelRuntime) -> dict[str, Any]:
    """Reconcile the configured model with the node inventory.

    Never switches the model and never falls back to a mock: a missing inventory
    is ``unavailable`` and an absent configured model is a ``mismatch``.
    """
    configured = _configured_model(runtime)
    try:
        models = runtime.list_models()
    except Exception as error:  # noqa: BLE001 - classify, never echo details
        raise ModelConsistencyError(
            f"model inventory request failed ({type(error).__name__})",
            kind="unavailable",
        ) from error
    if not isinstance(models, list):
        raise ModelConsistencyError("model inventory was not a list", kind="unavailable")
    available: list[str] = []
    matched = False
    for item in models:
        if not isinstance(item, dict):
            continue
        model_id = item.get("id", item.get("name"))
        if isinstance(model_id, str) and model_id.strip():
            available.append(model_id.strip())
            if model_id.strip() == configured:
                matched = True
    if not matched:
        raise ModelConsistencyError(
            f"configured model {configured!r} is not present on the node",
            kind="mismatch",
        )
    return {"configured": configured, "available": available, "consistent": True}


def _enforce_model_consistency(runtime: ModelRuntime) -> dict[str, Any]:
    try:
        return check_model_consistency(runtime)
    except ModelConsistencyError as error:
        status_code = 502 if error.kind == "unavailable" else 409
        raise HTTPException(
            status_code=status_code,
            detail=f"model consistency check failed ({error.kind})",
        ) from error


@app.get("/")
def root() -> dict[str, str]:
    return {"name": "DevRelay-X", "version": __version__}


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/api/v1/runtime/identify")
def runtime_identify() -> dict[str, Any]:
    runtime = get_runtime()
    identity = runtime.identify()
    details: dict[str, Any] = {}
    details_fn = getattr(runtime, "get_runtime_details", None)
    if callable(details_fn):
        try:
            details = details_fn()
        except Exception as error:  # noqa: BLE001 - report status, never secrets
            details = {"backend_status": "unavailable", "error": type(error).__name__}
    return {"runtime": identity, "details": details}


@app.get("/api/v1/runtime/models")
def runtime_models() -> dict[str, Any]:
    runtime = get_runtime()
    return _enforce_model_consistency(runtime)


@app.get("/api/v1/runtime/health")
def runtime_health() -> dict[str, Any]:
    runtime = get_runtime()
    connect_fn = getattr(runtime, "connect", None)
    try:
        if callable(connect_fn):
            node = connect_fn()
            _enforce_model_consistency(runtime)
            return {"status": "ok", "node": node}
        if runtime.health_check():
            _enforce_model_consistency(runtime)
            return {"status": "ok"}
    except HTTPException:
        raise
    except Exception as error:  # noqa: BLE001 - redact underlying message
        raise HTTPException(
            status_code=502,
            detail=f"runtime health failed ({type(error).__name__})",
        ) from error
    raise HTTPException(status_code=502, detail="runtime unhealthy")


@app.post("/api/v1/generate")
def generate(request: GenerateRequest) -> dict[str, str]:
    runtime = get_runtime()
    _enforce_model_consistency(runtime)
    try:
        text = runtime.generate(request.prompt)
    except Exception as error:  # noqa: BLE001 - redact underlying message
        raise HTTPException(
            status_code=502,
            detail=f"generation failed ({type(error).__name__})",
        ) from error
    return {"content": text}