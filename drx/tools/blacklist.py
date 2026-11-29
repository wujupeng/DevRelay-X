"""Command blacklist for bash_exec tool."""

import re


class CommandBlockedError(RuntimeError):
    pass


_BLOCKED_PATTERNS = (
    re.compile(r"\bgit\s+remotes?\b"),
    re.compile(r"\bgit\s+merge\b"),
    re.compile(r"\bgit\s+push\b"),
    re.compile(r"\bgit\s+fetch\b"),
    re.compile(r"\bgit\s+force\b"),
    re.compile(r"\bdeploy\b"),
    re.compile(r"\bcurl\b"),
    re.compile(r"\bwget\b"),
    re.compile(r"\bchmod\b"),
    re.compile(r"\bchown\b"),
    re.compile(r"\brm\s+-rf\s+/\b"),
    re.compile(r"\bsudo\b"),
    re.compile(r"\bshutdown\b"),
    re.compile(r"\breboot\b"),
    re.compile(r"\bmkfs\b"),
    re.compile(r"\bdd\s+if="),
)


class CommandBlacklist:
    """Block dangerous shell commands by pattern matching on command prefix."""

    def is_blocked(self, command: str) -> bool:
        if not command or not command.strip():
            return False
        for pattern in _BLOCKED_PATTERNS:
            if pattern.search(command):
                return True
        return False

    def check(self, command: str) -> None:
        if self.is_blocked(command):
            raise CommandBlockedError(f"command is blocked by policy: {command}")