import hashlib
import json
from pathlib import Path

import pytest

from drx.agent.coding_actions import (
    CodingAction,
    CodingActionError,
    CodingActionProtocol,
)


def _plan(actions: list[dict[str, object]], *, complete: bool = True) -> str:
    return json.dumps(
        {"actions": actions, "complete": complete, "summary": "update code"}
    )


def test_parser_accepts_only_structured_file_actions() -> None:
    plan = CodingActionProtocol.parse(
        _plan(
            [
                {
                    "tool": "create_file",
                    "arguments": {
                        "path": "src/new.py",
                        "content": "value = 1\n",
                        "expected_sha256": None,
                    },
                }
            ]
        )
    )

    assert plan.complete
    assert plan.actions[0].tool == "create_file"


@pytest.mark.parametrize(
    "action",
    [
        {"tool": "bash_exec", "arguments": {"command": "python -m pytest"}},
        {
            "tool": "create_file",
            "arguments": {
                "path": "../outside.py",
                "content": "x = 1\n",
                "expected_sha256": None,
            },
        },
        {
            "tool": "create_file",
            "arguments": {
                "path": "C:/outside.py",
                "content": "x = 1\n",
                "expected_sha256": None,
            },
        },
        {
            "tool": "edit_file",
            "arguments": {
                "path": "src/code.py",
                "old_string": "x = 1",
                "new_string": "x = 2",
            },
        },
    ],
)
def test_parser_rejects_unsafe_or_incomplete_actions(
    action: dict[str, object],
) -> None:
    with pytest.raises(CodingActionError):
        CodingActionProtocol.parse(_plan([action]))


def test_action_execution_creates_and_hash_checks_workspace_file(
    tmp_path: Path,
) -> None:
    protocol = CodingActionProtocol()
    created = protocol.execute(
        CodingAction(
            "create_file",
            {
                "path": "src/new.py",
                "content": "value = 1\n",
                "expected_sha256": None,
            },
        ),
        workspace=tmp_path,
        run_id="run-1",
        iteration_id="iteration-1",
        passed_gates=frozenset({"G0_ENVIRONMENT", "G1_WORKSPACE", "G2_TASK"}),
    )
    target = tmp_path / "src" / "new.py"
    expected_hash = hashlib.sha256(target.read_bytes()).hexdigest()

    edited = protocol.execute(
        CodingAction(
            "edit_file",
            {
                "path": "src/new.py",
                "old_string": "value = 1",
                "new_string": "value = 2",
                "expected_sha256": expected_hash,
            },
        ),
        workspace=tmp_path,
        run_id="run-1",
        iteration_id="iteration-1",
        passed_gates=frozenset({"G0_ENVIRONMENT", "G1_WORKSPACE", "G2_TASK"}),
    )

    assert target.read_text(encoding="utf-8") == "value = 2\n"
    assert created.evidence.output_sha256 == expected_hash
    assert edited.evidence.output_sha256 == hashlib.sha256(
        target.read_bytes()
    ).hexdigest()
    assert "value = 2" not in str(CodingActionProtocol.evidence_dict(edited))


def test_action_execution_rejects_stale_file_hash(tmp_path: Path) -> None:
    target = tmp_path / "code.py"
    target.write_text("value = 1\n", encoding="utf-8")
    stale_hash = hashlib.sha256(b"value = old\n").hexdigest()
    protocol = CodingActionProtocol()

    with pytest.raises(CodingActionError, match="changed before"):
        protocol.execute(
            CodingAction(
                "edit_file",
                {
                    "path": "code.py",
                    "old_string": "value = 1",
                    "new_string": "value = 2",
                    "expected_sha256": stale_hash,
                },
            ),
            workspace=tmp_path,
            run_id="run-1",
            iteration_id="iteration-1",
            passed_gates=frozenset({"G0_ENVIRONMENT", "G1_WORKSPACE", "G2_TASK"}),
        )

    assert target.read_text(encoding="utf-8") == "value = 1\n"


def test_action_execution_rejects_symlink_escape(tmp_path: Path) -> None:
    outside = tmp_path.parent / f"{tmp_path.name}-outside"
    outside.mkdir()
    (outside / "secret.py").write_text("value = 1\n", encoding="utf-8")
    link = tmp_path / "linked"
    try:
        link.symlink_to(outside, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlink creation is not available in this environment")

    with pytest.raises(CodingActionError, match="reparse point"):
        CodingActionProtocol().execute(
            CodingAction("read_file", {"path": "linked/secret.py"}),
            workspace=tmp_path,
            run_id="run-1",
            iteration_id="iteration-1",
            passed_gates=frozenset({"G0_ENVIRONMENT", "G1_WORKSPACE", "G2_TASK"}),
        )
