"""Tool JSON schema registry for OpenAI Function Calling."""

from collections.abc import Mapping


_FILE_READ_SCHEMA = {
    "type": "function",
    "function": {
        "name": "file_read",
        "description": "Read the content of a file inside the workspace.",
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
            },
            "required": ["path", "content"],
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
            },
            "required": ["path", "old_string", "new_string"],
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

_ALL_SCHEMAS = (
    _FILE_READ_SCHEMA,
    _FILE_WRITE_SCHEMA,
    _FILE_EDIT_SCHEMA,
    _BASH_EXEC_SCHEMA,
    _SEARCH_SCHEMA,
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