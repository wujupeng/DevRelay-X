"""Runtime factory with fallback strategy. Never silently uses mock."""

from drx.audit.logger import AuditLogger
from drx.runtime.config import RuntimeConfig
from drx.runtime.http import LocalHTTPRuntime


class RuntimeUnavailableError(RuntimeError):
    pass


class RuntimeFactory:
    """Create model runtimes by mode with explicit fallback."""

    @staticmethod
    def create(
        config: RuntimeConfig,
        *,
        remote_config=None,
        audit_logger: AuditLogger | None = None,
    ) -> object:
        audit = audit_logger or AuditLogger()
        if config.mode == "local":
            runtime = LocalHTTPRuntime(config)
            audit.append(
                "",
                "runtime",
                {"mode": "local", "model": config.model, "created": True},
            )
            return runtime
        if config.mode == "remote_gpu":
            if remote_config is None:
                if config.fallback_on_remote_failure == "local":
                    runtime = LocalHTTPRuntime(config)
                    audit.append(
                        "",
                        "runtime",
                        {
                            "mode": "remote_gpu",
                            "fallback": "local",
                            "reason": "remote_config not provided",
                        },
                    )
                    return runtime
                raise RuntimeUnavailableError(
                    "remote GPU mode requested but no remote_config provided"
                )
            try:
                from drx.runtime.remote_gpu import RemoteGpuRuntimeAdapter

                runtime = RemoteGpuRuntimeAdapter(remote_config)
                audit.append(
                    "",
                    "runtime",
                    {
                        "mode": "remote_gpu",
                        "endpoint": remote_config.endpoint,
                        "created": True,
                    },
                )
                return runtime
            except Exception as error:
                if config.fallback_on_remote_failure == "local":
                    runtime = LocalHTTPRuntime(config)
                    audit.append(
                        "",
                        "runtime",
                        {
                            "mode": "remote_gpu",
                            "fallback": "local",
                            "reason": str(error),
                        },
                    )
                    return runtime
                raise RuntimeUnavailableError(
                    f"remote GPU unavailable and fallback disabled: {error}"
                ) from error
        runtime = LocalHTTPRuntime(config)
        return runtime