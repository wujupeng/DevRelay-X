"""Tool executors with workspace security boundaries."""

import hashlib
import json
import os
import re
import stat
import subprocess
import threading
import time
from pathlib import Path, PureWindowsPath
from typing import Protocol

from drx.agent.config import TestConfig
from drx.evidence.execution import redact_secrets
from drx.execution.test_runner import TestRunner
from drx.git.environment import git_environment
from drx.tools.blacklist import CommandBlacklist

_BLOCKED_FILE_PATTERNS = (
    re.compile(r"^\.env.*$", re.IGNORECASE),
    re.compile(r"^id_rsa$", re.IGNORECASE),
    re.compile(r"^id_ed25519$", re.IGNORECASE),
    re.compile(r".*\.pem$", re.IGNORECASE),
    re.compile(r".*\.key$", re.IGNORECASE),
    re.compile(r".*\.p12$", re.IGNORECASE),
    re.compile(r".*\.pfx$", re.IGNORECASE),
    re.compile(r".*\.p7b$", re.IGNORECASE),
    re.compile(r"^credentials(\.json)?$", re.IGNORECASE),
)

_BINARY_SIGNATURES = (b"\x00", b"\x89PNG", b"\xff\xd8\xff", b"GIF8", b"PK\x03\x04")
_MAX_TEXT_FILE_BYTES = 256 * 1024
_EXCLUDED_DIRECTORIES = frozenset(
    {".git", "node_modules", ".venv", "venv", "__pycache__", "target", "dist", "build"}
)
_REPARSE_POINT = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)


def _is_sensitive_name(name: str) -> bool:
    return any(pattern.match(name) for pattern in _BLOCKED_FILE_PATTERNS)


class PathViolationError(RuntimeError):
    pass


class ToolExecutionError(RuntimeError):
    pass


class ToolCallResult:
    __slots__ = ("tool", "output", "success", "error", "duration_ms")

    def __init__(
        self,
        tool: str,
        output: str,
        success: bool = True,
        error: str = "",
        duration_ms: int = 0,
    ) -> None:
        self.tool = tool
        self.output = output
        self.success = success
        self.error = error
        self.duration_ms = duration_ms


def _validate_path(workspace_root: Path, requested: str) -> Path:
    if not isinstance(requested, str) or not requested or "\x00" in requested:
        raise PathViolationError("workspace path is invalid")
    windows_path = PureWindowsPath(requested)
    relative = Path(requested)
    if (
        "\\" in requested
        or windows_path.is_absolute()
        or windows_path.drive
        or relative.is_absolute()
        or any(part in {"", ".", ".."} for part in requested.split("/"))
        or ":" in requested
    ):
        raise PathViolationError(
            "path escapes workspace or is not a safe relative path"
        )
    root = workspace_root.resolve()
    candidate = root.joinpath(*relative.parts)
    current = root
    for part in relative.parts:
        current = current / part
        try:
            metadata = current.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(metadata.st_mode) or (
            getattr(metadata, "st_file_attributes", 0) & _REPARSE_POINT
        ):
            raise PathViolationError("workspace path traverses a reparse point")
    candidate = candidate.resolve(strict=False)
    try:
        candidate.relative_to(root)
    except ValueError as error:
        raise PathViolationError(
            f"path escapes workspace: {requested}"
        ) from error
    name = candidate.name
    for pattern in _BLOCKED_FILE_PATTERNS:
        if pattern.match(name):
            raise PathViolationError(f"access to sensitive file is denied: {name}")
    if ".git" in candidate.parts:
        raise PathViolationError("access to .git internals is denied")
    return candidate


def _is_binary(content: bytes) -> bool:
    if any(content.startswith(sig) for sig in _BINARY_SIGNATURES):
        return True
    return b"\x00" in content[:8192]


def _check_expected_sha256(path: Path, expected: object) -> None:
    if not isinstance(expected, str) or not re.fullmatch(r"[a-f0-9]{64}", expected):
        raise ToolExecutionError("expected_sha256 must be a lowercase SHA-256 digest")
    try:
        actual = hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError as error:
        raise ToolExecutionError("file could not be revalidated before writing") from error
    if actual != expected:
        raise ToolExecutionError("file changed after the coding action was prepared")


class ToolExecutor(Protocol):
    def execute(self, args: dict, *, workspace: Path) -> ToolCallResult: ...


class FileReadExecutor:
    def execute(self, args: dict, *, workspace: Path) -> ToolCallResult:
        start = time.monotonic()
        path = _validate_path(workspace, args.get("path", ""))
        if not path.is_file():
            raise ToolExecutionError(f"file not found: {path}")
        if path.stat().st_size > _MAX_TEXT_FILE_BYTES:
            raise ToolExecutionError("file exceeds the text read size limit")
        try:
            raw_content = path.read_bytes()
            if _is_binary(raw_content):
                raise ToolExecutionError("binary files cannot be read as text")
            content = raw_content.decode("utf-8", errors="strict")
        except UnicodeDecodeError as error:
            raise ToolExecutionError("binary files cannot be read as text") from error
        output = json.dumps(
            {
                "path": args["path"],
                "sha256": hashlib.sha256(raw_content).hexdigest(),
                "content": redact_secrets(content),
            },
            ensure_ascii=True,
        )
        return ToolCallResult(
            "file_read",
            output,
            duration_ms=int((time.monotonic() - start) * 1000),
        )


class FileWriteExecutor:
    def execute(self, args: dict, *, workspace: Path) -> ToolCallResult:
        start = time.monotonic()
        path = _validate_path(workspace, args.get("path", ""))
        if path.exists() and path.is_symlink():
            raise PathViolationError("symlink access is denied")
        if "expected_sha256" not in args:
            raise ToolExecutionError("file write requires an expected SHA-256 digest")
        expected = args["expected_sha256"]
        if expected is None:
            if path.exists():
                raise ToolExecutionError(
                    "file appeared after the coding action was prepared"
                )
        else:
            if not path.is_file():
                raise ToolExecutionError("expected file is unavailable")
            _check_expected_sha256(path, expected)
        content = args.get("content", "")
        if not isinstance(content, str) or len(content.encode("utf-8")) > _MAX_TEXT_FILE_BYTES:
            raise ToolExecutionError("text content is invalid or exceeds the size limit")
        if _is_binary(content.encode("utf-8")):
            raise ToolExecutionError("binary content is not allowed")
        path.parent.mkdir(parents=True, exist_ok=True)
        path = _validate_path(workspace, args.get("path", ""))
        try:
            path.write_bytes(content.encode("utf-8"))
        except OSError as error:
            raise ToolExecutionError("workspace file could not be written") from error
        if path.read_bytes() != content.encode("utf-8"):
            raise ToolExecutionError("workspace file write could not be verified")
        return ToolCallResult(
            "file_write",
            f"wrote {len(content)} chars to {args.get('path')}",
            duration_ms=int((time.monotonic() - start) * 1000),
        )


class FileEditExecutor:
    def execute(self, args: dict, *, workspace: Path) -> ToolCallResult:
        start = time.monotonic()
        path = _validate_path(workspace, args.get("path", ""))
        if not path.is_file():
            raise ToolExecutionError(f"file not found: {path}")
        if path.stat().st_size > _MAX_TEXT_FILE_BYTES:
            raise ToolExecutionError("file exceeds the text edit size limit")
        old_string = args.get("old_string", "")
        new_string = args.get("new_string", "")
        if "expected_sha256" not in args:
            raise ToolExecutionError("file edit requires an expected SHA-256 digest")
        _check_expected_sha256(path, args["expected_sha256"])
        try:
            original = path.read_bytes()
            if _is_binary(original):
                raise ToolExecutionError("binary files cannot be edited as text")
            content = original.decode("utf-8", errors="strict")
        except OSError as error:
            raise ToolExecutionError("file could not be read before editing") from error
        except UnicodeDecodeError as error:
            raise ToolExecutionError("binary files cannot be edited as text") from error
        occurrences = content.count(old_string)
        if occurrences == 0:
            raise ToolExecutionError("old_string not found in file")
        if occurrences > 1:
            raise ToolExecutionError(
                f"old_string matches {occurrences} times; must be unique"
            )
        updated = content.replace(old_string, new_string, 1).encode("utf-8")
        try:
            path.write_bytes(updated)
        except OSError as error:
            raise ToolExecutionError("workspace edit could not be written") from error
        if path.read_bytes() != updated:
            raise ToolExecutionError("workspace edit could not be verified")
        return ToolCallResult(
            "file_edit",
            f"edited {args.get('path')}",
            duration_ms=int((time.monotonic() - start) * 1000),
        )


class FileDeleteExecutor:
    def execute(self, args: dict, *, workspace: Path) -> ToolCallResult:
        start = time.monotonic()
        raw_path = args.get("path", "")
        path = _validate_path(workspace, raw_path)
        if not path.is_file():
            raise ToolExecutionError("delete target is not a regular file")
        if path.stat().st_size > _MAX_TEXT_FILE_BYTES:
            raise ToolExecutionError("delete target exceeds the size limit")
        if "expected_sha256" not in args:
            raise ToolExecutionError("delete requires an expected SHA-256 digest")
        _check_expected_sha256(path, args["expected_sha256"])
        path.unlink()
        _validate_path(workspace, raw_path)
        if path.exists():
            raise ToolExecutionError("workspace file deletion could not be verified")
        return ToolCallResult(
            "file_delete",
            f"deleted {raw_path}",
            duration_ms=int((time.monotonic() - start) * 1000),
        )


class FileListExecutor:
    MAX_RESULTS = 1000

    def execute(self, args: dict, *, workspace: Path) -> ToolCallResult:
        start = time.monotonic()
        raw_path = args.get("path")
        root = (
            _validate_path(workspace, raw_path)
            if raw_path is not None
            else workspace.resolve()
        )
        if not root.is_dir():
            raise ToolExecutionError("list_files target is not a directory")
        results: list[str] = []
        for directory, directories, filenames in os.walk(root, followlinks=False):
            current = Path(directory)
            directories[:] = [
                name
                for name in sorted(directories)
                if name.lower() not in _EXCLUDED_DIRECTORIES
                and not _is_reparse_point(current / name)
            ]
            for name in sorted(filenames):
                path = current / name
                if _is_reparse_point(path) or _is_sensitive_name(name):
                    continue
                relative = path.relative_to(workspace.resolve()).as_posix()
                if ".git" in Path(relative).parts:
                    continue
                results.append(relative)
                if len(results) >= self.MAX_RESULTS:
                    results.append("[truncated]")
                    break
            if results and results[-1] == "[truncated]":
                break
        return ToolCallResult(
            "list_files",
            "\n".join(results),
            duration_ms=int((time.monotonic() - start) * 1000),
        )


class GitReadExecutor:
    def __init__(self, operation: str, *, max_output_bytes: int = 256 * 1024) -> None:
        if operation not in {"status", "diff"}:
            raise ValueError("unsupported Git read operation")
        self.operation = operation
        self.max_output_bytes = max_output_bytes

    def execute(self, args: dict, *, workspace: Path) -> ToolCallResult:
        del args
        start = time.monotonic()
        root = workspace.resolve()
        if self.operation == "status":
            result = subprocess.run(
                ["git", "status", "--short", "--untracked-files=all"],
                cwd=root,
                check=False,
                capture_output=True,
                timeout=30,
                env=git_environment(),
            )
        else:
            changed = subprocess.run(
                ["git", "diff", "--name-only", "-z", "HEAD", "--"],
                cwd=root,
                check=False,
                capture_output=True,
                timeout=30,
                env=git_environment(),
            )
            if changed.returncode:
                raise ToolExecutionError("Git diff file enumeration failed")
            paths = [
                raw.decode("utf-8", errors="replace")
                for raw in changed.stdout.split(b"\0")
                if raw
            ]
            safe_paths = [
                raw
                for raw in paths
                if not Path(raw).is_absolute()
                and ".." not in Path(raw).parts
                and ".git" not in Path(raw).parts
                and not _is_sensitive_name(Path(raw).name)
                and not _is_reparse_point(root / Path(raw))
            ]
            result = (
                subprocess.run(
                    [
                        "git",
                        "diff",
                        "--no-ext-diff",
                        "--no-textconv",
                        "--binary",
                        "HEAD",
                        "--",
                        *safe_paths,
                    ],
                    cwd=root,
                    check=False,
                    capture_output=True,
                    timeout=30,
                    env=git_environment(),
                )
                if safe_paths
                else subprocess.CompletedProcess(
                    ["git", "diff"], 0, stdout=b"", stderr=b""
                )
            )
        if result.returncode:
            raise ToolExecutionError("Git read operation failed")
        output = redact_secrets(result.stdout.decode("utf-8", errors="replace"))
        if len(result.stdout) > self.max_output_bytes:
            output = output[: self.max_output_bytes] + "\n[truncated]"
        return ToolCallResult(
            f"git_{self.operation}",
            output,
            duration_ms=int((time.monotonic() - start) * 1000),
        )


class RunTestExecutor:
    def __init__(
        self,
        timeout_seconds: int = 600,
        *,
        cancel_event: threading.Event | None = None,
    ) -> None:
        self.runner = TestRunner(TestConfig(timeout_seconds=timeout_seconds))
        self.cancel_event = cancel_event

    def execute(self, args: dict, *, workspace: Path) -> ToolCallResult:
        del args
        start = time.monotonic()
        evidence = self.runner.run(workspace, cancel_event=self.cancel_event)
        import json

        return ToolCallResult(
            "run_test",
            json.dumps(evidence.to_dict(), ensure_ascii=True),
            success=evidence.passed,
            error="" if evidence.passed else "test suite failed",
            duration_ms=int((time.monotonic() - start) * 1000),
        )


def _is_reparse_point(path: Path) -> bool:
    try:
        metadata = path.lstat()
    except OSError:
        return True
    return stat.S_ISLNK(metadata.st_mode) or bool(
        getattr(metadata, "st_file_attributes", 0) & _REPARSE_POINT
    )


class BashExecExecutor:
    def __init__(
        self,
        timeout_seconds: int = 30,
        blacklist: CommandBlacklist | None = None,
    ) -> None:
        self.timeout = timeout_seconds
        self._blacklist = blacklist or CommandBlacklist()

    def execute(self, args: dict, *, workspace: Path) -> ToolCallResult:
        start = time.monotonic()
        command = args.get("command", "")
        self._blacklist.check(command)
        timeout = args.get("timeout_seconds") or self.timeout
        env = {
            key: value
            for key, value in os.environ.items()
            if key in {"PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "HOME", "USERPROFILE"}
        }
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["GIT_CONFIG_GLOBAL"] = os.devnull
        env["GIT_CONFIG_SYSTEM"] = os.devnull
        env["GIT_TERMINAL_PROMPT"] = "0"
        try:
            result = subprocess.run(
                command,
                shell=True,
                cwd=str(workspace),
                env=env,
                check=False,
                capture_output=True,
                text=True,
                timeout=timeout,
            )
            output = (result.stdout or "") + (result.stderr or "")
            return ToolCallResult(
                "bash_exec",
                output,
                success=result.returncode == 0,
                error="" if result.returncode == 0 else f"exit code {result.returncode}",
                duration_ms=int((time.monotonic() - start) * 1000),
            )
        except subprocess.TimeoutExpired:
            return ToolCallResult(
                "bash_exec",
                "",
                success=False,
                error=f"command timed out after {timeout}s",
                duration_ms=int((time.monotonic() - start) * 1000),
            )


class SearchExecutor:
    MAX_RESULTS = 50

    def execute(self, args: dict, *, workspace: Path) -> ToolCallResult:
        start = time.monotonic()
        pattern = args.get("pattern", "")
        subpath = args.get("path", "")
        search_root = _validate_path(workspace, subpath) if subpath else workspace.resolve()
        if not search_root.is_dir():
            search_root = search_root.parent
        matches: list[str] = []
        try:
            compiled = re.compile(pattern)
        except re.error as error:
            raise ToolExecutionError(f"invalid regex: {error}") from error
        root = workspace.resolve()
        for directory, directories, filenames in os.walk(
            search_root, followlinks=False
        ):
            current = Path(directory)
            directories[:] = [
                name
                for name in sorted(directories)
                if name.lower() not in _EXCLUDED_DIRECTORIES
                and not _is_reparse_point(current / name)
            ]
            for name in sorted(filenames):
                file_path = current / name
                if _is_reparse_point(file_path) or any(
                    blocked.match(name) for blocked in _BLOCKED_FILE_PATTERNS
                ):
                    continue
                if file_path.stat().st_size > _MAX_TEXT_FILE_BYTES:
                    continue
                try:
                    raw_content = file_path.read_bytes()
                    if _is_binary(raw_content):
                        continue
                    content = raw_content.decode("utf-8", errors="strict")
                except (OSError, UnicodeDecodeError):
                    continue
                for line_no, line in enumerate(content.splitlines(), start=1):
                    if compiled.search(line):
                        rel = file_path.relative_to(root).as_posix()
                        safe_line = redact_secrets(line.strip()[:200])
                        matches.append(f"{rel}:{line_no}:{safe_line}")
                        if len(matches) >= self.MAX_RESULTS:
                            break
                if len(matches) >= self.MAX_RESULTS:
                    break
            if len(matches) >= self.MAX_RESULTS:
                break
        return ToolCallResult(
            "search",
            "\n".join(matches) if matches else "no matches",
            duration_ms=int((time.monotonic() - start) * 1000),
        )