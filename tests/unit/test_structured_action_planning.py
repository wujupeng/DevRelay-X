import re

import pytest

from drx.agent.coding_actions import CodingActionError, CodingActionProtocol
from drx.agent.local import (
    STRUCTURED_ACTION_EXISTING_FILE_EXAMPLE,
    STRUCTURED_ACTION_NEW_FILE_EXAMPLE,
    STRUCTURED_ACTION_PLANNING_RULES,
    LocalCodingAgent,
)
from drx.execution.prompt import TaskPromptBuilder

_SHA256 = re.compile(r"^[a-f0-9]{64}$")
_ZERO_SHA = "0" * 64


def _structured_prompt() -> str:
    agent = LocalCodingAgent.__new__(LocalCodingAgent)
    agent.prompt_builder = TaskPromptBuilder()
    agent.structured_actions = True
    return agent.build_task_prompt(
        project_id="p",
        project_name="P",
        task_id="t",
        objective="o",
        acceptance_criteria=("c",),
        workspace_path="/ws",
        workspace_context="ctx",
    )


def _tools(example: str) -> list[str]:
    return [action.tool for action in CodingActionProtocol.parse(example).actions]


def test_new_file_example_only_uses_create_file() -> None:
    assert _tools(STRUCTURED_ACTION_NEW_FILE_EXAMPLE) == [
        "create_file",
        "create_file",
    ]


def test_new_file_example_expected_sha256_is_null() -> None:
    plan = CodingActionProtocol.parse(STRUCTURED_ACTION_NEW_FILE_EXAMPLE)
    assert all(
        action.arguments["expected_sha256"] is None for action in plan.actions
    )


def test_new_file_example_has_no_zero_sha() -> None:
    assert _ZERO_SHA not in STRUCTURED_ACTION_NEW_FILE_EXAMPLE
    plan = CodingActionProtocol.parse(STRUCTURED_ACTION_NEW_FILE_EXAMPLE)
    for action in plan.actions:
        assert action.arguments["expected_sha256"] != _ZERO_SHA


def test_new_file_example_excludes_existing_file_tools() -> None:
    assert '"edit_file"' not in STRUCTURED_ACTION_NEW_FILE_EXAMPLE
    assert '"write_file"' not in STRUCTURED_ACTION_NEW_FILE_EXAMPLE
    assert '"delete_file"' not in STRUCTURED_ACTION_NEW_FILE_EXAMPLE


def test_existing_file_example_uses_real_format_sha() -> None:
    plan = CodingActionProtocol.parse(STRUCTURED_ACTION_EXISTING_FILE_EXAMPLE)
    assert [action.tool for action in plan.actions] == ["edit_file", "write_file"]
    for action in plan.actions:
        digest = action.arguments["expected_sha256"]
        assert isinstance(digest, str)
        assert _SHA256.fullmatch(digest)
        assert digest != _ZERO_SHA


def test_both_examples_are_parser_valid_with_unique_paths() -> None:
    for example in (
        STRUCTURED_ACTION_NEW_FILE_EXAMPLE,
        STRUCTURED_ACTION_EXISTING_FILE_EXAMPLE,
    ):
        plan = CodingActionProtocol.parse(example)
        paths = [action.arguments["path"] for action in plan.actions]
        assert len(paths) == len(set(paths))
        assert plan.complete is True
        assert "delete_file" not in {action.tool for action in plan.actions}


def test_single_action_per_path_rule_still_enforced() -> None:
    assert "at most ONE action" in STRUCTURED_ACTION_PLANNING_RULES
    duplicate = (
        '{"actions":['
        '{"tool":"create_file","arguments":{"path":"dup.py",'
        '"content":"x","expected_sha256":null}},'
        '{"tool":"create_file","arguments":{"path":"dup.py",'
        '"content":"y","expected_sha256":null}}'
        '],"complete":true,"summary":"dup"}'
    )
    with pytest.raises(CodingActionError, match="same path more than once"):
        CodingActionProtocol.parse(duplicate)


def test_unjustified_delete_is_still_prohibited() -> None:
    assert "Use delete_file ONLY when the task explicitly requires" in (
        STRUCTURED_ACTION_PLANNING_RULES
    )
    assert "Never delete a file and recreate" in STRUCTURED_ACTION_PLANNING_RULES
    assert '"delete_file"' not in STRUCTURED_ACTION_NEW_FILE_EXAMPLE
    assert '"delete_file"' not in STRUCTURED_ACTION_EXISTING_FILE_EXAMPLE
    missing_sha = (
        '{"actions":[{"tool":"delete_file","arguments":{"path":"x.py"}}],'
        '"complete":true,"summary":"x"}'
    )
    with pytest.raises(CodingActionError):
        CodingActionProtocol.parse(missing_sha)


def test_structured_prompt_emits_both_scenario_examples() -> None:
    prompt = _structured_prompt()
    assert "STRUCTURED ACTION PLANNING RULES" in prompt
    assert "Rule A - target file does NOT exist" in prompt
    assert "Rule B - target file ALREADY exists" in prompt
    assert "SCENARIO EXAMPLE 1" in prompt
    assert "SCENARIO EXAMPLE 2" in prompt
    assert STRUCTURED_ACTION_NEW_FILE_EXAMPLE in prompt
    assert STRUCTURED_ACTION_EXISTING_FILE_EXAMPLE in prompt
    assert "Schema-valid example JSON object" not in prompt
    assert "STRUCTURED_ACTION_EXAMPLE" not in prompt
    assert "===FILE:" not in prompt
    assert "===INSERT:" not in prompt


def test_planning_rules_require_create_file_with_null_for_new_files() -> None:
    assert "use create_file with expected_sha256=null" in (
        STRUCTURED_ACTION_PLANNING_RULES
    )
    assert "Do NOT put 64 zeros" in STRUCTURED_ACTION_PLANNING_RULES
    assert "Never fabricate or reuse another file's SHA" in (
        STRUCTURED_ACTION_PLANNING_RULES
    )
