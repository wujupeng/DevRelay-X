from dataclasses import dataclass

from drx.evidence.execution import redact_secrets


@dataclass(frozen=True, slots=True)
class TaskPromptInput:
    project_id: str
    project_name: str
    task_id: str
    objective: str
    acceptance_criteria: tuple[str, ...]
    workspace_path: str
    required_tests: tuple[str, ...]
    workspace_context: str = ""


class TaskPromptBuilder:
    def build(self, task: TaskPromptInput) -> str:
        criteria = (
            "\n".join(
                f"- {redact_secrets(item)}" for item in task.acceptance_criteria
            )
            or "- None supplied"
        )
        tests = (
            "\n".join(f"- {item}" for item in task.required_tests)
            or "- Run detected project tests"
        )
        return f"""You are a local coding agent working only on the assigned task.

Project: {task.project_name} (ID: {task.project_id})
Task ID: {task.task_id}
Objective:
{redact_secrets(task.objective)}

Acceptance criteria:
{criteria}

Required tests:
{tests}

Repository context:
{redact_secrets(task.workspace_context) or "[no supported text files found]"}

Allowed workspace: {task.workspace_path}

Output format for NEW files (output the complete file content):

===FILE: path/to/new_file.py===
<complete file content here>
===ENDFILE===

Output format for MODIFYING existing files (output only the lines to insert):

===INSERT: path/to/existing_file.py===
AFTER: <exact text from a line in the file, content is inserted after that line>
<lines to insert>
===ENDINSERT===

Rules:
- For new files, use ===FILE:...=== and output the COMPLETE file content.
- For modifying existing files, use ===INSERT:...=== and output ONLY the new lines to insert.
- The AFTER: line must contain exact text from an existing line in the file. Content is inserted after the first matching line.
- You may output multiple blocks (FILE and/or INSERT) for different files.
- Do not use markdown fences. Do not add explanations outside the blocks.

Do not merge, push, deploy, or modify Git remotes.
Do not access or modify any repository outside the allowed workspace.
Do not fabricate test output, Git state, or evidence.
Do not declare or imply Gate PASS; only DevRelay-X evaluates acceptance.

DevRelay-X will write your files, execute the configured tests, and
collect Git and test evidence independently."""
