"""Tool JSON schema registry for OpenAI Function Calling."""

from collections.abc import Mapping

_FILE_READ_SCHEMA = {
    "type": "function",
    "function": {
        "name": "file_read",
        "description": (
            "Read a workspace file. Returns JSON with its UTF-8 content and "
            "the SHA-256 digest of the exact on-disk bytes."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "Workspace-relative file path.",
                }
            },
            "required": ["path"],
            "additionalProperties": False,
        },
    },
}

_FILE_WRITE_SCHEMA = {
    "type": "function",
    "function": {
        "name": "file_write",
        "description": "Write content to a file inside the workspace.",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "content": {"type": "string"},
                "expected_sha256": {
                    "type": ["string", "null"],
                    "pattern": "^[a-f0-9]{64}$",
                },
            },
            "required": ["path", "content", "expected_sha256"],
            "additionalProperties": False,
        },
    },
}

_FILE_EDIT_SCHEMA = {
    "type": "function",
    "function": {
        "name": "file_edit",
        "description": "Replace a unique old_string with new_string in a workspace file.",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "old_string": {"type": "string"},
                "new_string": {"type": "string"},
                "expected_sha256": {
                    "type": "string",
                    "pattern": "^[a-f0-9]{64}$",
                },
            },
            "required": [
                "path",
                "old_string",
                "new_string",
                "expected_sha256",
            ],
            "additionalProperties": False,
        },
    },
}

_BASH_EXEC_SCHEMA = {
    "type": "function",
    "function": {
        "name": "bash_exec",
        "description": "Execute a shell command inside the workspace sandbox.",
        "parameters": {
            "type": "object",
            "properties": {
                "command": {"type": "string"},
                "timeout_seconds": {"type": "integer", "minimum": 1},
            },
            "required": ["command"],
            "additionalProperties": False,
        },
    },
}

_SEARCH_SCHEMA = {
    "type": "function",
    "function": {
        "name": "search",
        "description": "Search for a pattern in workspace files.",
        "parameters": {
            "type": "object",
            "properties": {
                "pattern": {"type": "string"},
                "path": {"type": "string", "description": "Optional subdirectory."},
            },
            "required": ["pattern"],
            "additionalProperties": False,
        },
    },
}

_FILE_DELETE_SCHEMA = {
    "type": "function",
    "function": {
        "name": "file_delete",
        "description": "Delete a file inside the workspace after a hash check.",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "expected_sha256": {
                    "type": "string",
                    "pattern": "^[a-f0-9]{64}$",
                },
            },
            "required": ["path", "expected_sha256"],
            "additionalProperties": False,
        },
    },
}

_LIST_FILES_SCHEMA = {
    "type": "function",
    "function": {
        "name": "list_files",
        "description": "List files inside the workspace or a workspace subdirectory.",
        "parameters": {
            "type": "object",
            "properties": {"path": {"type": "string"}},
            "additionalProperties": False,
        },
    },
}

_RUN_TEST_SCHEMA = {
    "type": "function",
    "function": {
        "name": "run_test",
        "description": "Run the configured test suite in the isolated workspace.",
        "parameters": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
}

_GIT_STATUS_SCHEMA = {
    "type": "function",
    "function": {
        "name": "git_status",
        "description": "Read the real Git working-tree status.",
        "parameters": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
}

_GIT_DIFF_SCHEMA = {
    "type": "function",
    "function": {
        "name": "git_diff",
        "description": "Read the real Git diff for the isolated workspace.",
        "parameters": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
}

_ALL_SCHEMAS = (
    _FILE_READ_SCHEMA,
    _FILE_WRITE_SCHEMA,
    _FILE_EDIT_SCHEMA,
    _FILE_DELETE_SCHEMA,
    _LIST_FILES_SCHEMA,
    _BASH_EXEC_SCHEMA,
    _SEARCH_SCHEMA,
    _RUN_TEST_SCHEMA,
    _GIT_STATUS_SCHEMA,
    _GIT_DIFF_SCHEMA,
)


class ToolSchemaRegistry:
    """Declare tool schemas compliant with OpenAI Function Calling."""

    _SCHEMAS: Mapping[str, dict] = {
        schema["function"]["name"]: schema for schema in _ALL_SCHEMAS
    }

    def schemas(self) -> list[dict]:
        return [dict(schema) for schema in _ALL_SCHEMAS]

    def get(self, name: str) -> dict | None:
        schema = self._SCHEMAS.get(name)
        return dict(schema) if schema is not None else None

    def names(self) -> tuple[str, ...]:
        return tuple(self._SCHEMAS)