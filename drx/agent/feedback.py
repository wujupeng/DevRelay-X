"""Failure feedback builder for multi-iteration retry."""

from drx.evidence.execution import redact_secrets


class FailureFeedbackBuilder:
    """Construct structured failure feedback prompts for iterative retry."""

    MAX_SECTION_CHARS = 20_000

    def build(
        self,
        failed_tests_output: str,
        current_diff: str,
        iteration_index: int,
        *,
        test_command: tuple[str, ...] = (),
        exit_code: int | None = None,
        stdout: str = "",
        stderr: str = "",
        current_code: str = "",
    ) -> str:
        safe_output = self._safe(failed_tests_output)
        safe_diff = self._safe(current_diff)
        safe_stdout = self._safe(stdout)
        safe_stderr = self._safe(stderr)
        safe_code = self._safe(current_code)
        return (
            f"<failure_feedback>\n"
            f"  <iteration>{iteration_index}</iteration>\n"
            f"  <test_command>{' '.join(test_command)}</test_command>\n"
            f"  <exit_code>{exit_code}</exit_code>\n"
            f"  <stdout>\n{safe_stdout}\n  </stdout>\n"
            f"  <stderr>\n{safe_stderr}\n  </stderr>\n"
            f"  <current_relevant_code>\n{safe_code}\n  </current_relevant_code>\n"
            f"  <failed_tests>\n{safe_output}\n  </failed_tests>\n"
            f"  <previous_diff>\n{safe_diff}\n  </previous_diff>\n"
            f"  <instruction>"
            f"The previous diff was applied but tests failed. "
            f"Use the task, current code, previous diff, test command, exit code, "
            f"stdout, and stderr to produce a corrected workspace change that fixes "
            f"the failing tests without breaking passing ones."
            f"  </instruction>\n"
            f"</failure_feedback>"
        )

    @classmethod
    def _safe(cls, value: str) -> str:
        return redact_secrets(value)[: cls.MAX_SECTION_CHARS]