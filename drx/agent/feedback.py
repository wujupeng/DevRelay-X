"""Failure feedback builder for multi-iteration retry."""

from drx.evidence.execution import redact_secrets


class FailureFeedbackBuilder:
    """Construct structured failure feedback prompts for iterative retry."""

    def build(self, failed_tests_output: str, current_diff: str, iteration_index: int) -> str:
        safe_output = redact_secrets(failed_tests_output)
        safe_diff = redact_secrets(current_diff)
        return (
            f"<failure_feedback>\n"
            f"  <iteration>{iteration_index}</iteration>\n"
            f"  <failed_tests>\n{safe_output}\n  </failed_tests>\n"
            f"  <previous_diff>\n{safe_diff}\n  </previous_diff>\n"
            f"  <instruction>"
            f"The previous diff was applied but tests failed. "
            f"Analyze the failure output above and produce a corrected unified diff "
            f"that fixes the failing tests without breaking passing ones."
            f"  </instruction>\n"
            f"</failure_feedback>"
        )