import json
from typing import Any

from drx.agent.coding_action_request_schema import CODING_ACTION_REQUEST_SCHEMA
from drx.agent.coding_actions import _ALLOWED_TOOLS

EXPECTED_REQUIRED: dict[str, set[str]] = {
    "read_file": {"path"},
    "list_files": set(),
    "search_files": {"pattern"},
    "write_file": {"path", "content", "expected_sha256"},
    "create_file": {"path", "content", "expected_sha256"},
    "edit_file": {"path", "old_string", "new_string", "expected_sha256"},
    "delete_file": {"path", "expected_sha256"},
    "run_test": set(),
    "git_status": set(),
    "git_diff": set(),
}
EXPECTED_OPTIONAL: dict[str, set[str]] = {
    "list_files": {"path"},
    "search_files": {"path"},
}


def _action_map() -> dict[str, dict[str, Any]]:
    items = CODING_ACTION_REQUEST_SCHEMA["properties"]["actions"]["items"]["oneOf"]
    mapping: dict[str, dict[str, Any]] = {}
    for item in items:
        tool = item["properties"]["tool"]["enum"][0]
        arguments = item["properties"]["arguments"]
        mapping[tool] = {
            "required": set(arguments["required"]),
            "properties": set(arguments.get("properties", {})),
            "arguments": arguments,
        }
    return mapping


def test_outer_contract_matches_parser_keys_and_limits() -> None:
    schema = CODING_ACTION_REQUEST_SCHEMA
    assert schema["type"] == "object"
    assert schema["additionalProperties"] is False
    assert set(schema["required"]) == {"actions", "complete", "summary"}
    assert set(schema["properties"]) == {"actions", "complete", "summary"}
    assert schema["properties"]["actions"]["maxItems"] == 8
    assert schema["properties"]["complete"] == {"type": "boolean"}
    assert schema["properties"]["summary"]["maxLength"] == 1000


def test_tool_enum_matches_parser_allowlist() -> None:
    assert set(_action_map()) == _ALLOWED_TOOLS


def test_argument_shapes_match_parser_contract() -> None:
    mapping = _action_map()
    for tool, required in EXPECTED_REQUIRED.items():
        optional = EXPECTED_OPTIONAL.get(tool, set())
        assert mapping[tool]["required"] == required
        assert mapping[tool]["properties"] == required | optional


def test_mutation_sha_and_create_null_constraints() -> None:
    mapping = _action_map()
    create_args = mapping["create_file"]["arguments"]["properties"]
    assert create_args["expected_sha256"] == {"type": "null"}
    for tool in ("write_file", "edit_file", "delete_file"):
        sha = mapping[tool]["arguments"]["properties"]["expected_sha256"]
        assert sha["type"] == "string"
        assert sha["pattern"] == r"^[a-f0-9]{64}$"


def test_schema_is_json_serializable() -> None:
    json.dumps(CODING_ACTION_REQUEST_SCHEMA)