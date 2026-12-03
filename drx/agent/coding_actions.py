"""Strict structured coding actions for the production Agent path."""

import hashlib
import json
import re
import stat
import threading
from dataclasses import asdict, dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any
from uuid import uuid4

from drx.agent.capabilities import AgentCapabilities, AgentCapability
from drx.evidence.execution import redact_secrets
from drx.policy.engine import PolicyEngine
from drx.runtime.types import ToolCall
from drx.tools.dispatcher import ToolDispatcher

_ALLOWED_TOOLS = frozenset(
    {
        "read_file",
        "list_files",
        "search_files",
        "write_file",
        "create_file",
        "edit_file",
        "delete_file",
        "run_test",
        "git_status",
        "git_diff",
    }
)
_SAFE_ACTIONS = frozenset(
    {
        "tool.file_read",
        "tool.list_files",
        "tool.search",
        "tool.file_write",
        "tool.file_edit",
        "tool.file_delete",
        "tool.run_test",
        "tool.git_status",
        "tool.git_diff",
    }
)
_SAFE_CAPABILITIES = AgentCapabilities(
    tuple(
        AgentCapability(capability, capability)
        for capability in (
            "tool-dispatch",
            "tool-file-read",
            "tool-list-files",
            "tool-run-test",
            "tool-git-status",
            "tool-git-diff",
            "tool-file-write",
            "tool-file-edit",
            "tool-file-delete",
            "tool-search",
        )
    )
)
_SHA256 = re.compile(r"^[a-f0-9]{64}$")
_DISPATCH_NAMES = {
    "read_file": "file_read",
    "list_files": "list_files",
    "search_files": "search",
    "write_file": "file_write",
    "create_file": "file_write",
    "edit_file": "file_edit",
    "delete_file": "file_delete",
    "run_test": "run_test",
    "git_status": "git_status",
    "git_diff": "git_diff",
}


class CodingActionError(ValueError):
    """A model action was malformed, unsafe, or could not be verified."""


class CodingActionSyntaxError(CodingActionError):
    """The model response is not syntactically valid JSON."""


@dataclass(frozen=True, slots=True)
class CodingAction:
    tool: str
    arguments: dict[str, Any]


@dataclass(frozen=True, slots=True)
class CodingActionPlan:
    actions: tuple[CodingAction, ...]
    complete: bool
    summary: str


@dataclass(frozen=True, slots=True)
class CodingActionEvidence:
    tool: str
    path: str
    before_sha256: str
    input_sha256: str
    output_sha256: str
    duration_ms: int


@dataclass(frozen=True, slots=True)
class CodingActionResult:
    evidence: CodingActionEvidence
    output: str


class CodingActionProtocol:
    MAX_RESPONSE_CHARS = 256_000
    MAX_ACTIONS_PER_RESPONSE = 8
    MAX_FILE_BYTES = 256 * 1024
    MAX_FEEDBACK_CHARS = 20_000

    def __init__(
        self,
        *,
        cancel_event: threading.Event | None = None,
        capabilities: AgentCapabilities | None = None,
    ) -> None:
        self._dispatcher = ToolDispatcher(
            PolicyEngine(allowed_actions=_SAFE_ACTIONS),
            capabilities=capabilities or _SAFE_CAPABILITIES,
            cancel_event=cancel_event,
        )

    @staticmethod
    def instructions() -> str:
        return """Return exactly one JSON object with this shape:
{"actions":[{"tool":"<allowed tool>","arguments":{...}}],"complete":true,"summary":"short result"}

Allowed actions:
- read_file: {"path":"workspace-relative/path"}; output contains JSON with exact
  on-disk sha256 and UTF-8 content
- list_files: {"path":"optional workspace-relative directory"}
- search_files: {"pattern":"regular expression","path":"optional workspace-relative directory"}
- create_file: {"path":"new-file","content":"complete UTF-8 text","expected_sha256":null}
- write_file: {"path":"existing-file","content":"complete UTF-8 text",
  "expected_sha256":"SHA-256 of current file"}
- edit_file: {"path":"existing-file","old_string":"unique exact text",
  "new_string":"replacement text","expected_sha256":"SHA-256 of current file"}
- delete_file: {"path":"existing-file","expected_sha256":"SHA-256 of current file"}
- run_test, git_status, git_diff: no arguments

For create_file, expected_sha256 must be null; mutations of existing files must
provide their current SHA-256. Never write binary files.
Use only the listed workspace tools. Do not request shell, network, credentials,
deployment, or operations outside these actions. Set complete=true only
when the requested code changes are finished. Do not include Markdown fences."""

    @classmethod
    def parse(cls, output: str) -> CodingActionPlan:
        if not isinstance(output, str) or not output.strip():
            raise CodingActionError("model returned an empty coding-action response")
        if len(output) > cls.MAX_RESPONSE_CHARS:
            raise CodingActionError("coding-action response exceeded the size limit")
        try:
            payload = json.loads(output)
        except json.JSONDecodeError as error:
            raise CodingActionSyntaxError(
                "model response was not strict JSON"
            ) from error
        if not isinstance(payload, dict) or set(payload) != {
            "actions",
            "complete",
            "summary",
        }:
            raise CodingActionError("coding-action response has an invalid object shape")
        actions_raw = payload["actions"]
        if (
            not isinstance(actions_raw, list)
            or len(actions_raw) > cls.MAX_ACTIONS_PER_RESPONSE
        ):
            raise CodingActionError("coding-action list is invalid or too large")
        if not isinstance(payload["complete"], bool):
            raise CodingActionError("coding-action completion flag must be boolean")
        summary = payload["summary"]
        if not isinstance(summary, str) or len(summary) > 1000:
            raise CodingActionError("coding-action summary is invalid")

        actions: list[CodingAction] = []
        mutating_paths: set[str] = set()
        for item in actions_raw:
            if (
                not isinstance(item, dict)
                or set(item) != {"tool", "arguments"}
                or not isinstance(item["tool"], str)
                or item["tool"] not in _ALLOWED_TOOLS
                or not isinstance(item["arguments"], dict)
            ):
                raise CodingActionError("coding action is not explicitly permitted")
            name = item["tool"]
            arguments = item["arguments"]
            cls._validate_arguments(name, arguments)
            if name in {"write_file", "create_file", "edit_file", "delete_file"}:
                path = arguments["path"]
                if path in mutating_paths:
                    raise CodingActionError(
                        "a response cannot modify the same path more than once"
                    )
                mutating_paths.add(path)
            actions.append(CodingAction(name, arguments))
        return CodingActionPlan(tuple(actions), payload["complete"], summary)

    @classmethod
    def _validate_arguments(cls, tool: str, arguments: dict[str, Any]) -> None:
        required: dict[str, set[str]] = {
            "read_file": {"path"},
            "list_files": set(),
            "search_files": {"pattern"},
            "write_file": {"path", "content", "expected_sha256"},
            "create_file": {"path", "content", "expected_sha256"},
            "edit_file": {
                "path",
                "old_string",
                "new_string",
                "expected_sha256",
            },
            "delete_file": {"path", "expected_sha256"},
            "run_test": set(),
            "git_status": set(),
            "git_diff": set(),
        }
        optional: dict[str, set[str]] = {
            "list_files": {"path"},
            "search_files": {"path"},
        }
        keys = set(arguments)
        if not required[tool].issubset(keys) or keys - (
            required[tool] | optional.get(tool, set())
        ):
            raise CodingActionError(f"{tool} arguments have an invalid shape")

        if tool in {"read_file", "write_file", "create_file", "edit_file", "delete_file"}:
            cls._validate_relative_path(arguments["path"])
        if tool in {"list_files", "search_files"} and "path" in arguments:
            cls._validate_relative_path(arguments["path"])
        if tool in {"write_file", "create_file"}:
            content = arguments["content"]
            expected = arguments["expected_sha256"]
            if not isinstance(content, str):
                raise CodingActionError(f"{tool} content must be text")
            if len(content.encode("utf-8")) > cls.MAX_FILE_BYTES:
                raise CodingActionError(f"{tool} content exceeded the size limit")
            if tool == "create_file" and expected is not None:
                raise CodingActionError("create_file must use a null expected_sha256")
            if tool == "write_file" and (
                not isinstance(expected, str) or not _SHA256.fullmatch(expected)
            ):
                raise CodingActionError("write_file requires a valid expected_sha256")
        elif tool == "edit_file":
            old_string = arguments["old_string"]
            new_string = arguments["new_string"]
            expected = arguments["expected_sha256"]
            if (
                not isinstance(old_string, str)
                or not old_string
                or not isinstance(new_string, str)
                or len(new_string.encode("utf-8")) > cls.MAX_FILE_BYTES
                or not isinstance(expected, str)
                or not _SHA256.fullmatch(expected)
            ):
                raise CodingActionError("edit_file arguments are invalid")
        elif tool == "delete_file":
            expected = arguments["expected_sha256"]
            if not isinstance(expected, str) or not _SHA256.fullmatch(expected):
                raise CodingActionError("delete_file requires a valid expected_sha256")
        elif tool == "search_files":
            pattern = arguments["pattern"]
            if not isinstance(pattern, str) or not pattern or len(pattern) > 256:
                raise CodingActionError("search pattern is invalid")

    @staticmethod
    def _validate_relative_path(raw_path: object) -> PurePosixPath:
        if not isinstance(raw_path, str) or not raw_path or "\x00" in raw_path:
            raise CodingActionError("workspace path is invalid")
        windows_path = PureWindowsPath(raw_path)
        path = PurePosixPath(raw_path)
        if (
            "\\" in raw_path
            or windows_path.is_absolute()
            or windows_path.drive
            or path.is_absolute()
            or any(part in {"", ".", ".."} for part in raw_path.split("/"))
            or ":" in raw_path
        ):
            raise CodingActionError("workspace path must be a safe relative POSIX path")
        return path

    def execute(
        self,
        action: CodingAction,
        *,
        workspace: str | Path,
        run_id: str,
        iteration_id: str,
        passed_gates: frozenset[str],
    ) -> CodingActionResult:
        root = Path(workspace).resolve()
        path_text = action.arguments.get("path", "")
        target: Path | None = None
        before_digest = ""
        input_digest = ""
        expected_output_digest = ""
        if action.tool in {
            "read_file",
            "write_file",
            "create_file",
            "edit_file",
            "delete_file",
        }:
            target = self._validate_workspace_path(root, path_text)
            before_digest = self._file_digest(target)
            input_digest = self._action_input_digest(action)
            self._validate_precondition(action, target)
            if action.tool != "delete_file":
                expected_output_digest = self._expected_output_digest(action, target)
        elif "path" in action.arguments:
            self._validate_workspace_path(root, action.arguments["path"])

        dispatcher_name = _DISPATCH_NAMES[action.tool]
        dispatcher_arguments = dict(action.arguments)
        if action.tool == "read_file":
            dispatcher_arguments = {"path": path_text}
        elif action.tool == "search_files":
            dispatcher_arguments = dict(action.arguments)
        elif action.tool in {"write_file", "create_file"}:
            dispatcher_arguments = {
                **action.arguments,
                "expected_sha256": (
                    None if action.tool == "create_file"
                    else action.arguments["expected_sha256"]
                ),
            }
        elif action.tool == "edit_file":
            dispatcher_arguments = dict(action.arguments)
        elif action.tool == "delete_file":
            dispatcher_arguments = dict(action.arguments)
        call = ToolCall(
            id=uuid4().hex,
            name=dispatcher_name,
            arguments=json.dumps(dispatcher_arguments, ensure_ascii=True),
        )
        try:
            result = self._dispatcher.dispatch(
                call,
                workspace=root,
                iteration_id=iteration_id,
                run_id=run_id,
                passed_gates=passed_gates,
            )
        except (OSError, RuntimeError, ValueError) as error:
            raise CodingActionError(
                f"coding action '{action.tool}' was rejected: "
                f"{redact_secrets(str(error))[:500]}"
            ) from error

        after_digest = ""
        if target is not None and action.tool == "read_file":
            after_digest = before_digest
        elif target is not None and action.tool in {
            "write_file",
            "create_file",
            "edit_file",
            "delete_file",
        }:
            checked_target = self._validate_workspace_path(root, path_text)
            after_digest = self._file_digest(checked_target)
            if action.tool == "delete_file":
                if checked_target.exists():
                    raise CodingActionError("deleted file still exists")
            elif not after_digest or after_digest != expected_output_digest:
                raise CodingActionError("written file content did not match the requested action")
        output = redact_secrets(result.output)[: self.MAX_FEEDBACK_CHARS]
        evidence = CodingActionEvidence(
            tool=action.tool,
            path=path_text,
            before_sha256=before_digest,
            input_sha256=input_digest,
            output_sha256=after_digest or hashlib.sha256(
                output.encode("utf-8")
            ).hexdigest(),
            duration_ms=result.duration_ms,
        )
        return CodingActionResult(evidence=evidence, output=output)

    @staticmethod
    def _validate_workspace_path(root: Path, raw_path: str) -> Path:
        relative = CodingActionProtocol._validate_relative_path(raw_path)
        candidate = root.joinpath(*relative.parts)
        current = root
        reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
        for part in relative.parts:
            current = current / part
            try:
                metadata = current.lstat()
            except FileNotFoundError:
                continue
            if stat.S_ISLNK(metadata.st_mode) or (
                getattr(metadata, "st_file_attributes", 0) & reparse_flag
            ):
                raise CodingActionError("workspace path traverses a reparse point")
        try:
            candidate.resolve(strict=False).relative_to(root)
        except ValueError as error:
            raise CodingActionError("workspace path escapes the managed workspace") from error
        return candidate

    @classmethod
    def _validate_precondition(cls, action: CodingAction, target: Path) -> None:
        if action.tool == "read_file":
            if not target.is_file() or target.stat().st_size > cls.MAX_FILE_BYTES:
                raise CodingActionError("file_read target is missing or too large")
            return
        if action.tool not in {
            "write_file",
            "create_file",
            "edit_file",
            "delete_file",
        }:
            return
        expected = action.arguments["expected_sha256"]
        exists = target.exists()
        if expected is None:
            if action.tool != "create_file" or exists:
                raise CodingActionError("file creation precondition did not match")
            return
        if not exists or not target.is_file():
            raise CodingActionError("file modification target is unavailable")
        if target.stat().st_size > cls.MAX_FILE_BYTES:
            raise CodingActionError("file modification target exceeded the size limit")
        if cls._file_digest(target) != expected:
            raise CodingActionError("file changed before the coding action was applied")

    @staticmethod
    def _file_digest(path: Path) -> str:
        if not path.is_file():
            return ""
        try:
            return hashlib.sha256(path.read_bytes()).hexdigest()
        except OSError as error:
            raise CodingActionError("workspace file could not be hashed") from error

    @staticmethod
    def _action_input_digest(action: CodingAction) -> str:
        value = json.dumps(
            action.arguments,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
        )
        return hashlib.sha256(value.encode("utf-8")).hexdigest()

    @staticmethod
    def _expected_output_digest(action: CodingAction, target: Path) -> str:
        if action.tool in {"write_file", "create_file"}:
            content = action.arguments["content"]
        elif action.tool == "edit_file":
            try:
                content = target.read_bytes().decode("utf-8", errors="strict")
            except (OSError, UnicodeDecodeError) as error:
                raise CodingActionError("edit target is not readable UTF-8 text") from error
            old_string = action.arguments["old_string"]
            if content.count(old_string) != 1:
                raise CodingActionError("edit target did not contain one unique old string")
            content = content.replace(old_string, action.arguments["new_string"], 1)
        else:
            return ""
        return hashlib.sha256(content.encode("utf-8")).hexdigest()

    @staticmethod
    def evidence_dict(result: CodingActionResult) -> dict[str, object]:
        return asdict(result.evidence)
