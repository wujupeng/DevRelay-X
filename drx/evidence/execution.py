import re
from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any

_SECRET_PATTERNS = (
    re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._~+/=-]+"),
    re.compile(r"\b(?:ghp_|github_pat_|glpat-|sk-)[A-Za-z0-9_-]{12,}\b"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{30,}\b"),
    re.compile(r"\b(?:xox[baprs]-)[A-Za-z0-9-]{10,}\b"),
    re.compile(
        r"(?i)((?:api[_-]?key|[a-z0-9_-]*token|password|secret|credential)\s*[:=]\s*['\"]?)[^\s,'\";]+"
    ),
    re.compile(
        r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----",
        re.DOTALL,
    ),
)


def redact_secrets(value: str) -> str:
    redacted = value
    for pattern in _SECRET_PATTERNS:
        redacted = pattern.sub(r"\1[REDACTED]" if pattern.groups else "[REDACTED]", redacted)
    return redacted


def redact_metadata(value: Any) -> Any:
    if isinstance(value, dict):
        redacted: dict[str, Any] = {}
        for key, item in value.items():
            normalized_key = str(key).lower()
            if normalized_key in {
                "token_usage",
                "prompt_tokens",
                "completion_tokens",
            }:
                redacted[str(key)] = redact_metadata(item)
            elif re.search(
                r"(?i)(?:^|[_-])(?:authorization|token|password|secret|credential|private[_-]?key)(?:$|[_-])",
                normalized_key,
            ):
                redacted[str(key)] = "[REDACTED]"
            else:
                redacted[str(key)] = redact_metadata(item)
        return redacted
    if isinstance(value, (list, tuple)):
        return [redact_metadata(item) for item in value]
    if isinstance(value, str):
        return redact_secrets(value)
    return value


@dataclass(frozen=True, slots=True)
class AgentEvidence:
    task_id: str
    run_id: str
    agent_id: str
    runtime_id: str
    workspace: str
    started_at: datetime
    ended_at: datetime
    initial_commit: str
    final_commit: str
    branch: str
    commit_created: bool
    changed_files: tuple[str, ...]
    test_command: tuple[str, ...]
    test_exit_code: int | None
    test_stdout: str
    test_stderr: str
    test_output: str
    test_duration_seconds: float | None
    git_status: str
    diff_summary: str
    diff: str
    execution_result: str
    failure_reason: str
    gate_decision: str = "blocked"
    gate_results: tuple[dict[str, str], ...] = ()
    state_transitions: tuple[str, ...] = ()
    verification_digest: str = ""
    runtime_metadata: dict[str, Any] = field(default_factory=dict)
    workspace_id: str = ""
    created_at: datetime | None = None
    iteration_count: int = 0
    max_iterations: int = 0
    test_passed: bool | None = None
    tests_run: int = 0

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        if self.created_at is not None:
            data["created_at"] = self.created_at.isoformat()
        data["started_at"] = self.started_at.isoformat()
        data["ended_at"] = self.ended_at.isoformat()
        data["changed_files"] = list(self.changed_files)
        data["test_command"] = list(self.test_command)
        data["gate_results"] = list(self.gate_results)
        data["state_transitions"] = list(self.state_transitions)
        data["diff"] = redact_secrets(self.diff)
        data["test_stdout"] = redact_secrets(self.test_stdout)
        data["test_stderr"] = redact_secrets(self.test_stderr)
        data["test_output"] = redact_secrets(self.test_output)
        data["failure_reason"] = redact_secrets(self.failure_reason)
        data["runtime_metadata"] = redact_metadata(data["runtime_metadata"])
        data["artifacts"] = {
            "run.json": {
                "run_id": data["run_id"],
                "task_id": data["task_id"],
                "workspace_id": data["workspace_id"],
                "runtime_id": data["runtime_id"],
                "model": data["runtime_metadata"].get("model"),
                "status": data["state_transitions"][-1]
                if data["state_transitions"]
                else "",
                "iteration_count": data["iteration_count"],
                "max_iterations": data["max_iterations"],
                "created_at": data.get("created_at"),
                "started_at": data["started_at"],
                "finished_at": data["ended_at"],
            },
            "runtime.json": data["runtime_metadata"],
            "model.json": {
                "model": data["runtime_metadata"].get("model"),
                "token_usage": data["runtime_metadata"].get("token_usage"),
            },
            "actions.json": data["runtime_metadata"].get("coding_actions", []),
            "tests.json": {
                "command": data["test_command"],
                "exit_code": data["test_exit_code"],
                "stdout": data["test_stdout"],
                "stderr": data["test_stderr"],
                "duration_seconds": data["test_duration_seconds"],
                "passed": data["test_passed"],
                "failed": (
                    not data["test_passed"]
                    if data["test_passed"] is not None
                    else None
                ),
                "tests_run": data["tests_run"],
                "runs": data["runtime_metadata"].get("test_runs", []),
            },
            "git-status.txt": data["git_status"],
            "git-diff.patch": data["diff"],
            "timeline.json": {
                "transitions": data["state_transitions"],
                "started_at": data["started_at"],
                "finished_at": data["ended_at"],
            },
        }
        return data
