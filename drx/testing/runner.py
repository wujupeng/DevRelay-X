import os
import re
import subprocess
import sys
import time
from pathlib import Path

from drx.agent.config import TestConfig
from drx.evidence.test import TestEvidence
from drx.testing.detector import MultiLanguageTestDetector


class MultiLanguageTestRunner:
    _COMMANDS: dict[str, tuple[str, ...]] = {
        "pytest": (sys.executable, "-m", "pytest", "-q"),
        "go": ("go", "test", "-v", "./..."),
        "npm": ("npm", "test"),
        "cargo": ("cargo", "test"),
        "mvn": ("mvn", "test"),
        "ctest": ("ctest", "--test-dir", ".", "--output-on-failure"),
    }

    def __init__(self, config: TestConfig | None = None) -> None:
        self.config = config or TestConfig()
        self.detector = MultiLanguageTestDetector()

    def run(self, workspace: str | Path) -> list[TestEvidence]:
        root = Path(workspace).resolve()
        frameworks = (
            [self.config.framework]
            if self.config.framework != "auto"
            else self.detector.detect(root)
        )
        return [
            self._run_framework(root, framework)
            for framework in frameworks
            if framework in self._COMMANDS
        ]

    def _run_framework(self, root: Path, framework: str) -> TestEvidence:
        command = self._COMMANDS[framework]
        environment = {
            key: value
            for key, value in os.environ.items()
            if key in {"PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP"}
        }
        environment["PYTHONDONTWRITEBYTECODE"] = "1"
        environment["GIT_CONFIG_GLOBAL"] = os.devnull
        environment["GIT_CONFIG_SYSTEM"] = os.devnull
        environment["GIT_TERMINAL_PROMPT"] = "0"
        started = time.monotonic()
        try:
            result = subprocess.run(
                command,
                cwd=root,
                env=environment,
                check=False,
                capture_output=True,
                text=True,
                timeout=self.config.timeout_seconds,
            )
        except subprocess.TimeoutExpired as error:
            return TestEvidence(
                framework,
                command,
                None,
                self._decode_output(error.stdout),
                self._decode_output(error.stderr),
                time.monotonic() - started,
                0,
                False,
                True,
            )
        except OSError as error:
            return TestEvidence(
                framework,
                command,
                127,
                "",
                f"Unable to start {framework} test runner ({type(error).__name__})",
                time.monotonic() - started,
                0,
                False,
            )
        output = result.stdout + result.stderr
        tests_run = (
            1
            if framework == "npm" and result.returncode == 0
            else self._test_count(framework, output)
        )
        return TestEvidence(
            framework,
            command,
            result.returncode,
            result.stdout,
            result.stderr,
            time.monotonic() - started,
            tests_run,
            result.returncode == 0 and tests_run > 0,
        )

    @staticmethod
    def _test_count(framework: str, output: str) -> int:
        if framework == "pytest":
            return sum(
                int(match.group(1))
                for match in re.finditer(
                    r"(\d+) (?:passed|failed|skipped|xfailed|xpassed)",
                    output,
                )
            )
        if framework == "go":
            return output.count("\n--- PASS:")
        if framework == "npm":
            return 0
        if framework == "cargo":
            return sum(int(value) for value in re.findall(r"(\d+) passed;", output))
        if framework == "mvn":
            return sum(int(value) for value in re.findall(r"Tests run: (\d+)", output))
        if framework == "ctest":
            match = re.search(
                r"100% tests passed, \d+ tests? failed out of (\d+)",
                output,
            )
            return int(match.group(1)) if match else 0
        return 0

    @staticmethod
    def _decode_output(value: str | bytes | None) -> str:
        if isinstance(value, bytes):
            return value.decode(errors="replace")
        return value or ""
