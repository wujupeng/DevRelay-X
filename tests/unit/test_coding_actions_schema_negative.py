import json

import pytest

from drx.agent.coding_actions import CodingActionError, CodingActionProtocol


def _payload(**overrides: object) -> str:
    payload: dict[str, object] = {
        "actions": [],
        "complete": True,
        "summary": "x",
    }
    payload.update(overrides)
    return json.dumps(payload)


@pytest.mark.parametrize(
    "text",
    [
        '{"actions": [], "complete": true}',
        '{"actions": [], "complete": true, "summary": "x", "extra": 1}',
        '{"actions": "no", "complete": true, "summary": "x"}',
        '{"actions": [], "complete": "yes", "summary": "x"}',
        '{"actions": [], "complete": true, "summary": 5}',
        (
            '{"actions": [{"tool": "shell", "arguments": {}}], '
            '"complete": true, "summary": "x"}'
        ),
        (
            '{"actions": [{"tool": "read_file", "arguments": {}}], '
            '"complete": true, "summary": "x"}'
        ),
        (
            '{"actions": [{"tool": "create_file", "arguments": '
            '{"path": "../x", "content": "x", "expected_sha256": null}}], '
            '"complete": true, "summary": "x"}'
        ),
        "```json\n" + _payload() + "\n```",
        "Here is the JSON:\n" + _payload(),
        "===FILE: x.py===\nprint(1)\n===ENDFILE===",
    ],
)
def test_parser_rejects_invalid_or_unsafe_output(text: str) -> None:
    with pytest.raises(CodingActionError):
        CodingActionProtocol.parse(text)


def test_parser_accepts_valid_minimal_plan() -> None:
    plan = CodingActionProtocol.parse(_payload())
    assert plan.complete is True
    assert plan.actions == ()