import importlib.util
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

from drx.agent.config import TestConfig
from drx.evidence.test import TestEvidence
from drx.testing.runner import MultiLanguageTestRunner

TestResult = TestEvidence


class ExecutionCancelledError(RuntimeError):
    pass


class TestRunner:
    __test__ = False

    def __init__(self, config: TestConfig | None = None) -> None:
        self.config = config or TestConfig()
        self._multi = MultiLanguageTestRunner(self.config)

    def detect_framework(self, workspace: str | Path) -> str | None:
        root = Path(workspace)
        pytest_markers = (
            root / "pytest.ini",
            root / "pyproject.toml",
            root / "tests",
        )
        if any(path.exists() for path in pytest_markers) and (
            (root / "tests").exists()
            or (root / "pytest.ini").exists()
            or "[tool.pytest" in (root / "pyproject.toml").read_text(
                encoding="utf-8", errors="ignore"
            )
        ):
            return "pytest"
        if list(root.rglob("test*.py")) or list(root.rglob("*_test.py")):
            return "unittest"
        return None

    def run(
        self,
        workspace: str | Path,
        *,
        cancel_event: threading.Event | None = None,
    ) -> TestEvidence:
        root = Path(workspace).resolve()
        framework = self.config.framework
        detected = self.detect_framework(root) if framework == "auto" else framework
        if detected is None:
            raise FileNotFoundError("no supported Python test framework was detected")
        if detected == "pytest" and importlib.util.find_spec("pytest") is None:
            raise FileNotFoundError("pytest is not installed in the selected Python environment")
        command = (
            (sys.executable, "-m", "pytest", "-q")
            if detected == "pytest"
            else (sys.executable, "-m", "unittest", "discover")
        )
        env = {
            key: value
            for key, value in os.environ.items()
            if key in {"PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP"}
        }
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["GIT_CONFIG_GLOBAL"] = os.devnull
        env["GIT_CONFIG_SYSTEM"] = os.devnull
        env["GIT_TERMINAL_PROMPT"] = "0"
        start = time.monotonic()
        try:
            if cancel_event is None:
                result = subprocess.run(
                    command,
                    cwd=root,
                    env=env,
                    check=False,
                    capture_output=True,
                    text=True,
                    timeout=self.config.timeout_seconds,
                )
            else:
                result = self._run_cancellable(
                    command,
                    root,
                    env,
                    cancel_event,
                )
            duration = time.monotonic() - start
            output = result.stdout + result.stderr
            tests_run = self._test_count(detected, output)
            tests_passed = (
                self._pytest_passed_count(output)
                if detected == "pytest"
                else tests_run
            )
            return TestEvidence(
                detected,
                command,
                result.returncode,
                result.stdout,
                result.stderr,
                duration,
                tests_run,
                result.returncode == 0 and tests_run > 0 and tests_passed > 0,
            )
        except subprocess.TimeoutExpired as error:
            duration = time.monotonic() - start
            stdout = self._decode_output(error.stdout)
            stderr = self._decode_output(error.stderr)
            return TestEvidence(
                detected,
                command,
                None,
                stdout,
                stderr,
                duration,
                self._test_count(detected, stdout + stderr),
                False,
                True,
            )

    def _run_cancellable(
        self,
        command: tuple[str, ...],
        root: Path,
        env: dict[str, str],
        cancel_event: threading.Event,
    ) -> subprocess.CompletedProcess[str]:
        process = subprocess.Popen(
            command,
            cwd=root,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        deadline = time.monotonic() + self.config.timeout_seconds
        while True:
            if cancel_event.is_set():
                process.terminate()
                try:
                    process.communicate(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.communicate()
                raise ExecutionCancelledError("test execution was cancelled")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                process.kill()
                stdout, stderr = process.communicate()
                raise subprocess.TimeoutExpired(
                    command,
                    self.config.timeout_seconds,
                    output=stdout,
                    stderr=stderr,
                )
            try:
                stdout, stderr = process.communicate(timeout=min(0.1, remaining))
                return subprocess.CompletedProcess(
                    command,
                    process.returncode,
                    stdout,
                    stderr,
                )
            except subprocess.TimeoutExpired:
                continue

    @staticmethod
    def _test_count(framework: str, output: str) -> int:
        if framework == "pytest":
            return sum(
                int(match.group(1))
                for match in re.finditer(
                    r"(\d+) (?:passed|failed|skipped|xfailed|xpassed)", output
                )
            )
        match = re.search(r"Ran (\d+) tests?", output)
        return int(match.group(1)) if match else 0

    @staticmethod
    def _pytest_passed_count(output: str) -> int:
        return sum(
            int(match.group(1))
            for match in re.finditer(r"(\d+) passed", output)
        )

    @staticmethod
    def _decode_output(value: str | bytes | None) -> str:
        if isinstance(value, bytes):
            return value.decode(errors="replace")
        return value or ""
    def run_all(self, workspace: str | Path) -> list[TestEvidence]:
        """Delegate to MultiLanguageTestRunner for multi-framework support."""
        return self._multi.run(workspace)
