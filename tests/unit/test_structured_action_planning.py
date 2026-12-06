from drx.agent.coding_actions import CodingActionProtocol
from drx.agent.local import (
    STRUCTURED_ACTION_EXAMPLE,
    STRUCTURED_ACTION_PLANNING_RULES,
    LocalCodingAgent,
)
from drx.execution.prompt import TaskPromptBuilder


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


def test_structured_prompt_contains_action_planning_rules() -> None:
    prompt = _structured_prompt()
    assert "STRUCTURED ACTION PLANNING RULES" in prompt
    assert "at most ONE action" in prompt
    assert "delete_file ONLY when the task explicitly requires" in prompt
    assert "Never delete a file and recreate" in prompt
    assert "Schema-valid example JSON object" in prompt
    assert STRUCTURED_ACTION_EXAMPLE in prompt
    assert "===FILE:" not in prompt
    assert "===INSERT:" not in prompt


def test_planning_rules_require_create_file_for_new_files() -> None:
    assert "use create_file with expected_sha256=null" in (
        STRUCTURED_ACTION_PLANNING_RULES
    )


def test_example_is_parser_valid_and_has_no_duplicate_or_delete() -> None:
    plan = CodingActionProtocol.parse(STRUCTURED_ACTION_EXAMPLE)
    assert [action.tool for action in plan.actions] == ["edit_file", "write_file"]
    paths = [action.arguments["path"] for action in plan.actions]
    assert len(paths) == len(set(paths))
    assert "delete_file" not in {action.tool for action in plan.actions}
    assert plan.complete is True


def test_example_paths_and_sha_fields_match_tool_contract() -> None:
    plan = CodingActionProtocol.parse(STRUCTURED_ACTION_EXAMPLE)
    assert plan.actions[0].arguments["expected_sha256"] == "0" * 64
    assert plan.actions[1].arguments["expected_sha256"] == "0" * 64
    assert plan.actions[0].arguments["path"] == "calculator.py"
    assert plan.actions[1].arguments["path"] == "test_calculator.py"