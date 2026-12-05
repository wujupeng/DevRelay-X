"""JSON Schema for the structured coding-action generation request.

The schema mirrors the public keys, tool enum, required argument names, and
basic value types enforced by ``CodingActionProtocol``. The parser remains the
authoritative security boundary and additionally rejects unsafe paths, stale
SHA preconditions, duplicate mutations, and other semantic violations.
"""

from typing import Any

_SHA_PATTERN = r"^[a-f0-9]{64}$"
_PATH_PATTERN = r"^[A-Za-z0-9._-][A-Za-z0-9._/-]*$"
_MAX_CONTENT = 262_144


def _path_schema() -> dict[str, Any]:
    return {
        "type": "string",
        "minLength": 1,
        "maxLength": 4096,
        "pattern": _PATH_PATTERN,
        "description": (
            "Workspace-relative POSIX path. The parser additionally rejects "
            "absolute paths, drive prefixes, backslashes, '..' segments, and "
            "symlink traversal."
        ),
    }


def _sha_schema() -> dict[str, Any]:
    return {"type": "string", "pattern": _SHA_PATTERN}


def _action_schema(
    tool: str,
    arguments: dict[str, Any],
    required: list[str],
) -> dict[str, Any]:
    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["tool", "arguments"],
        "properties": {
            "tool": {"enum": [tool]},
            "arguments": {
                "type": "object",
                "additionalProperties": False,
                "properties": arguments,
                "required": required,
            },
        },
    }


_ACTIONS: list[dict[str, Any]] = [
    _action_schema("read_file", {"path": _path_schema()}, ["path"]),
    _action_schema("list_files", {"path": _path_schema()}, []),
    _action_schema(
        "search_files",
        {
            "pattern": {"type": "string", "minLength": 1, "maxLength": 256},
            "path": _path_schema(),
        },
        ["pattern"],
    ),
    _action_schema(
        "write_file",
        {
            "path": _path_schema(),
            "content": {"type": "string", "maxLength": _MAX_CONTENT},
            "expected_sha256": _sha_schema(),
        },
        ["path", "content", "expected_sha256"],
    ),
    _action_schema(
        "create_file",
        {
            "path": _path_schema(),
            "content": {"type": "string", "maxLength": _MAX_CONTENT},
            "expected_sha256": {"type": "null"},
        },
        ["path", "content", "expected_sha256"],
    ),
    _action_schema(
        "edit_file",
        {
            "path": _path_schema(),
            "old_string": {
                "type": "string",
                "minLength": 1,
                "maxLength": _MAX_CONTENT,
            },
            "new_string": {"type": "string", "maxLength": _MAX_CONTENT},
            "expected_sha256": _sha_schema(),
        },
        ["path", "old_string", "new_string", "expected_sha256"],
    ),
    _action_schema(
        "delete_file",
        {"path": _path_schema(), "expected_sha256": _sha_schema()},
        ["path", "expected_sha256"],
    ),
    _action_schema("run_test", {}, []),
    _action_schema("git_status", {}, []),
    _action_schema("git_diff", {}, []),
]

CODING_ACTION_REQUEST_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["actions", "complete", "summary"],
    "properties": {
        "actions": {
            "type": "array",
            "maxItems": 8,
            "items": {"oneOf": _ACTIONS},
        },
        "complete": {"type": "boolean"},
        "summary": {"type": "string", "maxLength": 1000},
    },
}