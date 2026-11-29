"""Tool dispatcher with policy enforcement and audit."""

import json
import uuid
from datetime import UTC, datetime
from pathlib import Path

from drx.audit.logger import AuditLogger
from drx.policy.engine import PolicyEngine
from drx.policy.engine import PolicyResult
from drx.agent.capabilities import AgentCapabilities, AgentCapability
from drx.tools.blacklist import CommandBlacklist, CommandBlockedError
from drx.tools.executors import (
    BashExecExecutor,
    FileEditExecutor,
    FileReadExecutor,
    FileWriteExecutor,
    PathViolationError,
    SearchExecutor,
    ToolCallResult,
    ToolExecutionError,
)
from drx.tools.schema import ToolSchemaRegistry
from drx.runtime.types import ToolCall


class PolicyDeniedError(RuntimeError):
    pass


class ToolDispatcher:
    """Dispatch tool calls after policy, blacklist, and path validation."""

    def __init__(
        self,
        policy_engine: PolicyEngine,
        audit_logger: AuditLogger | None = None,
        bash_timeout: int = 30,
        capabilities: AgentCapabilities | None = None,
    ) -> None:
        self._policy = policy_engine
        self._audit = audit_logger or AuditLogger()
        self._blacklist = CommandBlacklist()
        self._registry = ToolSchemaRegistry()
        self._executors = {
            "file_read": FileReadExecutor(),
            "file_write": FileWriteExecutor(),
            "file_edit": FileEditExecutor(),
            "bash_exec": BashExecExecutor(timeout_seconds=bash_timeout, blacklist=self._blacklist),
            "search": SearchExecutor(),
        }
        self._capabilities = capabilities or AgentCapabilities(
            tuple(
                AgentCapability(cap_id, cap_id)
                for cap_id in (
                    "tool-dispatch",
                    "tool-file-read",
                    "tool-file-write",
                    "tool-file-edit",
                    "tool-bash-exec",
                    "tool-search",
                )
            )
        )

    def dispatch(
        self,
        tool_call: ToolCall,
        *,
        workspace: Path,
        iteration_id: str,
        run_id: str,
        passed_gates: frozenset[str] = frozenset({"G0_ENVIRONMENT", "G1_WORKSPACE", "G2_TASK"}),
    ) -> ToolCallResult:
        action = f"tool.{tool_call.name}"
        result = self._policy.evaluate(
            action,
            capabilities=self._capabilities,
            passed_gates=passed_gates,
        )
        if not result.allowed:
            self._audit.append(
                run_id,
                "tool_call",
                {
                    "tool": tool_call.name,
                    "authorized": False,
                    "reason": result.reason,
                    "iteration_id": iteration_id,
                },
            )
            raise PolicyDeniedError(f"tool '{tool_call.name}' denied: {result.reason}")
        executor = self._executors.get(tool_call.name)
        if executor is None:
            raise PolicyDeniedError(f"unknown tool: {tool_call.name}")
        args = tool_call.parsed_arguments()
        try:
            call_result = executor.execute(args, workspace=workspace)
        except (CommandBlockedError, PathViolationError, ToolExecutionError) as error:
            self._audit.append(
                run_id,
                "tool_call",
                {
                    "tool": tool_call.name,
                    "authorized": True,
                    "rejected": True,
                    "reason": str(error),
                    "iteration_id": iteration_id,
                },
            )
            raise
        self._audit.append(
            run_id,
            "tool_call",
            {
                "tool": tool_call.name,
                "authorized": True,
                "success": call_result.success,
                "duration_ms": call_result.duration_ms,
                "iteration_id": iteration_id,
                "tool_call_id": tool_call.id,
            },
        )
        return call_result

    def schemas(self) -> list[dict]:
        return self._registry.schemas()