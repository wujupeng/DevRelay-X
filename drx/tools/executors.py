"""Tool executors with workspace security boundaries."""

import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Protocol

from drx.tools.blacklist import CommandBlacklist, CommandBlockedError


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
    candidate = (workspace_root / requested).resolve()
    try:
        candidate.relative_to(workspace_root.resolve())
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


class ToolExecutor(Protocol):
    def execute(self, args: dict, *, workspace: Path) -> ToolCallResult: ...


class FileReadExecutor:
    def execute(self, args: dict, *, workspace: Path) -> ToolCallResult:
        start = time.monotonic()
        path = _validate_path(workspace, args.get("path", ""))
        if not path.is_file():
            raise ToolExecutionError(f"file not found: {path}")
        if path.is_symlink():
            raise PathViolationError("symlink access is denied")
        try:
            content = path.read_text(encoding="utf-8", errors="strict")
        except UnicodeDecodeError as error:
            raise ToolExecutionError("binary files cannot be read as text") from error
        return ToolCallResult(
            "file_read",
            content,
            duration_ms=int((time.monotonic() - start) * 1000),
        )


class FileWriteExecutor:
    def execute(self, args: dict, *, workspace: Path) -> ToolCallResult:
        start = time.monotonic()
        path = _validate_path(workspace, args.get("path", ""))
        if path.exists() and path.is_symlink():
            raise PathViolationError("symlink access is denied")
        content = args.get("content", "")
        if _is_binary(content.encode("utf-8")):
            raise ToolExecutionError("binary content is not allowed")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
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
        old_string = args.get("old_string", "")
        new_string = args.get("new_string", "")
        content = path.read_text(encoding="utf-8")
        occurrences = content.count(old_string)
        if occurrences == 0:
            raise ToolExecutionError("old_string not found in file")
        if occurrences > 1:
            raise ToolExecutionError(
                f"old_string matches {occurrences} times; must be unique"
            )
        updated = content.replace(old_string, new_string, 1)
        path.write_text(updated, encoding="utf-8")
        return ToolCallResult(
            "file_edit",
            f"edited {args.get('path')}",
            duration_ms=int((time.monotonic() - start) * 1000),
        )


class BashExecExecutor:
    def __init__(self, timeout_seconds: int = 30, blacklist: CommandBlacklist | None = None) -> None:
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
        for file_path in search_root.rglob("*"):
            if not file_path.is_file():
                continue
            if ".git" in file_path.parts or any(
                p.match(file_path.name) for p in _BLOCKED_FILE_PATTERNS
            ):
                continue
            try:
                content = file_path.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            for line_no, line in enumerate(content.splitlines(), start=1):
                if compiled.search(line):
                    rel = file_path.relative_to(workspace.resolve()).as_posix()
                    matches.append(f"{rel}:{line_no}:{line.strip()[:200]}")
                    if len(matches) >= self.MAX_RESULTS:
                        break
            if len(matches) >= self.MAX_RESULTS:
                break
        return ToolCallResult(
            "search",
            "\n".join(matches) if matches else "no matches",
            duration_ms=int((time.monotonic() - start) * 1000),
        )