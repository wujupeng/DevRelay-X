"""Runtime factory with explicit local or remote runtime selection."""

import math

from drx.audit.logger import AuditLogger
from drx.runtime.config import RuntimeConfig
from drx.runtime.http import LocalHTTPRuntime
from drx.runtime.interface import ModelRuntime
from drx.runtime.local_ollama import LocalOllamaRuntimeAdapter
from drx.runtime.remote_gpu import RemoteGpuNodeConfig, RemoteGpuRuntimeAdapter
from drx.runtime.scheduler import RuntimeScheduler


class RuntimeUnavailableError(RuntimeError):
    pass


class RuntimeFactory:
    """Create model runtimes by mode with explicit fallback."""

    @staticmethod
    def create(
        config: RuntimeConfig,
        *,
        remote_config: RemoteGpuNodeConfig | None = None,
        audit_logger: AuditLogger | None = None,
    ) -> ModelRuntime:
        audit = audit_logger or AuditLogger()
        if config.type == "local_gpu":
            runtime = LocalOllamaRuntimeAdapter(config)
            audit.append(
                "",
                "runtime",
                {
                    "mode": "local_gpu",
                    "endpoint": config.endpoint,
                    "model": config.model,
                    "mock": False,
                    "created": True,
                },
            )
            return runtime
        if config.type == "remote_gpu":
            if config.ca_bundle_file is None:
                raise RuntimeUnavailableError(
                    "remote GPU runtime requires a trusted CA bundle"
                )
            remote_config = RemoteGpuNodeConfig(
                endpoint=config.endpoint,
                ca_bundle_file=config.ca_bundle_file,
                token_env_var=config.token_env_var,
                expected_node_id=config.expected_node_id,
                model_id=config.model,
                job_timeout_seconds=math.ceil(config.timeout_seconds),
                max_tokens=config.max_tokens,
                temperature=config.temperature,
            )
            try:
                remote_runtime = RemoteGpuRuntimeAdapter(remote_config)
            except Exception as error:
                raise RuntimeUnavailableError(
                    f"remote GPU runtime unavailable ({type(error).__name__})"
                ) from error
            audit.append(
                "",
                "runtime",
                {
                    "mode": "remote_gpu",
                    "endpoint": remote_config.endpoint,
                    "model": remote_config.model_id,
                    "created": True,
                },
            )
            return remote_runtime

        if config.mode == "local":
            local_runtime = LocalHTTPRuntime(config)
            audit.append(
                "",
                "runtime",
                {"mode": "local", "model": config.model, "created": True},
            )
            return local_runtime
        if config.mode == "remote_gpu":
            if remote_config is None:
                raise RuntimeUnavailableError(
                    "remote GPU mode requested but no remote_config provided"
                )
            try:
                legacy_config = remote_config.model_copy(
                    update={
                        "model_id": config.model,
                        "job_timeout_seconds": math.ceil(config.timeout_seconds),
                        "max_tokens": config.max_tokens,
                        "temperature": config.temperature,
                    }
                )
                legacy_runtime = RemoteGpuRuntimeAdapter(legacy_config)
                audit.append(
                    "",
                    "runtime",
                    {
                        "mode": "remote_gpu",
                        "endpoint": remote_config.endpoint,
                        "created": True,
                    },
                )
                return legacy_runtime
            except Exception as error:
                raise RuntimeUnavailableError(
                    f"remote GPU runtime unavailable ({type(error).__name__})"
                ) from error
        raise RuntimeUnavailableError(f"unsupported runtime type: {config.type}")

    @classmethod
    def create_scheduler(
        cls,
        configs: list[RuntimeConfig],
        *,
        remote_config: RemoteGpuNodeConfig | None = None,
        audit_logger: AuditLogger | None = None,
    ) -> RuntimeScheduler:
        if not configs:
            raise RuntimeUnavailableError("at least one runtime must be configured")
        runtimes: list[ModelRuntime] = []
        try:
            for index, config in enumerate(configs):
                runtimes.append(
                    cls.create(
                        config,
                        remote_config=remote_config if index == 0 else None,
                        audit_logger=audit_logger,
                    )
                )
            return RuntimeScheduler(runtimes)
        except (RuntimeError, ValueError, OSError):
            for runtime in runtimes:
                runtime.shutdown()
            raise