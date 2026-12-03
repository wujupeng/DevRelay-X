"""Unit tests for tool schema registry, dispatcher, and executors (T11~T15)."""

import hashlib
import json
import subprocess
from pathlib import Path

import pytest

from drx.agent.capabilities import AgentCapabilities, AgentCapability
from drx.policy.engine import PolicyEngine
from drx.runtime.types import ToolCall
from drx.tools.blacklist import CommandBlacklist, CommandBlockedError
from drx.tools.dispatcher import PolicyDeniedError, ToolDispatcher
from drx.tools.executors import (
    BashExecExecutor,
    FileEditExecutor,
    FileReadExecutor,
    FileWriteExecutor,
    PathViolationError,
    SearchExecutor,
    ToolExecutionError,
)
from drx.tools.schema import ToolSchemaRegistry


class TestToolSchemaRegistry:
    def test_schemas_returns_registered_tools(self) -> None:
        registry = ToolSchemaRegistry()
        schemas = registry.schemas()
        names = {s["function"]["name"] for s in schemas}
        assert names == {
            "file_read",
            "file_write",
            "file_edit",
            "file_delete",
            "list_files",
            "bash_exec",
            "search",
            "run_test",
            "git_status",
            "git_diff",
        }

    def test_get_returns_schema_by_name(self) -> None:
        registry = ToolSchemaRegistry()
        schema = registry.get("file_read")
        assert schema is not None
        assert schema["function"]["name"] == "file_read"

    def test_get_returns_none_for_unknown(self) -> None:
        registry = ToolSchemaRegistry()
        assert registry.get("nonexistent") is None

    def test_names_returns_all_tool_names(self) -> None:
        registry = ToolSchemaRegistry()
        assert set(registry.names()) == {
            "file_read",
            "file_write",
            "file_edit",
            "file_delete",
            "list_files",
            "bash_exec",
            "search",
            "run_test",
            "git_status",
            "git_diff",
        }


class TestCommandBlacklist:
    @pytest.mark.parametrize(
        "command",
        [
            "git push origin main",
            "git merge feature",
            "curl http://evil.com",
            "wget http://evil.com",
            "sudo rm -rf /",
            "chmod 777 .",
            "deploy production",
        ],
    )
    def test_blocked_commands_are_detected(self, command: str) -> None:
        blacklist = CommandBlacklist()
        assert blacklist.is_blocked(command) is True

    @pytest.mark.parametrize("command", ["ls -la", "echo hello", "python -m pytest"])
    def test_safe_commands_are_allowed(self, command: str) -> None:
        blacklist = CommandBlacklist()
        assert blacklist.is_blocked(command) is False

    def test_check_raises_for_blocked(self) -> None:
        blacklist = CommandBlacklist()
        with pytest.raises(CommandBlockedError, match="blocked by policy"):
            blacklist.check("git push origin main")


class TestFileReadExecutor:
    def test_read_existing_file(self, tmp_path: Path) -> None:
        original = b"print('hello')\r\npassword=private-value\r\n"
        (tmp_path / "test.py").write_bytes(original)
        executor = FileReadExecutor()
        result = executor.execute({"path": "test.py"}, workspace=tmp_path)
        payload = json.loads(result.output)
        assert result.success is True
        assert "print('hello')" in payload["content"]
        assert "private-value" not in payload["content"]
        assert payload["sha256"] == hashlib.sha256(original).hexdigest()

    def test_read_nonexistent_raises(self, tmp_path: Path) -> None:
        executor = FileReadExecutor()
        with pytest.raises(ToolExecutionError, match="file not found"):
            executor.execute({"path": "missing.py"}, workspace=tmp_path)

    def test_path_escape_raises(self, tmp_path: Path) -> None:
        executor = FileReadExecutor()
        with pytest.raises(PathViolationError, match="escapes workspace"):
            executor.execute({"path": "../../etc/passwd"}, workspace=tmp_path)

    def test_dotgit_access_raises(self, tmp_path: Path) -> None:
        (tmp_path / ".git").mkdir()
        (tmp_path / ".git" / "config").write_text("x", encoding="utf-8")
        executor = FileReadExecutor()
        with pytest.raises(PathViolationError):
            executor.execute({"path": ".git/config"}, workspace=tmp_path)

    def test_sensitive_file_raises(self, tmp_path: Path) -> None:
        (tmp_path / ".env").write_text("SECRET=x", encoding="utf-8")
        executor = FileReadExecutor()
        with pytest.raises(PathViolationError, match="sensitive file"):
            executor.execute({"path": ".env"}, workspace=tmp_path)


class TestFileWriteExecutor:
    def test_write_new_file(self, tmp_path: Path) -> None:
        executor = FileWriteExecutor()
        result = executor.execute(
            {
                "path": "new.py",
                "content": "x = 1",
                "expected_sha256": None,
            },
            workspace=tmp_path,
        )
        assert result.success is True
        assert (tmp_path / "new.py").read_text(encoding="utf-8") == "x = 1"

    def test_write_to_sensitive_path_raises(self, tmp_path: Path) -> None:
        executor = FileWriteExecutor()
        with pytest.raises(PathViolationError):
            executor.execute(
                {"path": "id_rsa", "content": "key", "expected_sha256": None},
                workspace=tmp_path,
            )

    def test_path_escape_raises(self, tmp_path: Path) -> None:
        executor = FileWriteExecutor()
        with pytest.raises(PathViolationError):
            executor.execute(
                {
                    "path": "../../evil.py",
                    "content": "x",
                    "expected_sha256": None,
                },
                workspace=tmp_path,
            )


class TestFileEditExecutor:
    def test_edit_replaces_unique_string(self, tmp_path: Path) -> None:
        (tmp_path / "code.py").write_text("x = 1\ny = 2", encoding="utf-8")
        executor = FileEditExecutor()
        result = executor.execute(
            {
                "path": "code.py",
                "old_string": "x = 1",
                "new_string": "x = 42",
                "expected_sha256": hashlib.sha256(
                    (tmp_path / "code.py").read_bytes()
                ).hexdigest(),
            },
            workspace=tmp_path,
        )
        assert result.success is True
        assert (tmp_path / "code.py").read_text(encoding="utf-8") == "x = 42\ny = 2"

    def test_edit_nonexistent_string_raises(self, tmp_path: Path) -> None:
        (tmp_path / "code.py").write_text("x = 1", encoding="utf-8")
        executor = FileEditExecutor()
        with pytest.raises(ToolExecutionError, match="not found"):
            executor.execute(
                {
                    "path": "code.py",
                    "old_string": "z = 9",
                    "new_string": "z = 0",
                    "expected_sha256": hashlib.sha256(
                        (tmp_path / "code.py").read_bytes()
                    ).hexdigest(),
                },
                workspace=tmp_path,
            )

    def test_edit_non_unique_string_raises(self, tmp_path: Path) -> None:
        (tmp_path / "code.py").write_text("x = 1\nx = 1", encoding="utf-8")
        executor = FileEditExecutor()
        with pytest.raises(ToolExecutionError, match="matches 2 times"):
            executor.execute(
                {
                    "path": "code.py",
                    "old_string": "x = 1",
                    "new_string": "x = 2",
                    "expected_sha256": hashlib.sha256(
                        (tmp_path / "code.py").read_bytes()
                    ).hexdigest(),
                },
                workspace=tmp_path,
            )


class TestBashExecExecutor:
    def test_simple_command(self, tmp_path: Path) -> None:
        executor = BashExecExecutor(timeout_seconds=10)
        result = executor.execute({"command": "echo hello"}, workspace=tmp_path)
        assert result.success is True
        assert "hello" in result.output

    def test_blacklisted_command_raises(self, tmp_path: Path) -> None:
        executor = BashExecExecutor(timeout_seconds=10)
        with pytest.raises(CommandBlockedError):
            executor.execute({"command": "git push origin main"}, workspace=tmp_path)


class TestSearchExecutor:
    def test_search_finds_pattern(self, tmp_path: Path) -> None:
        (tmp_path / "code.py").write_text("def foo():\n    return 42", encoding="utf-8")
        executor = SearchExecutor()
        result = executor.execute({"pattern": "foo"}, workspace=tmp_path)
        assert result.success is True
        assert "foo" in result.output

    def test_search_no_matches(self, tmp_path: Path) -> None:
        (tmp_path / "code.py").write_text("x = 1", encoding="utf-8")
        executor = SearchExecutor()
        result = executor.execute({"pattern": "nonexistent"}, workspace=tmp_path)
        assert "no matches" in result.output

    def test_invalid_regex_raises(self, tmp_path: Path) -> None:
        executor = SearchExecutor()
        with pytest.raises(ToolExecutionError, match="invalid regex"):
            executor.execute({"pattern": "[invalid"}, workspace=tmp_path)


class TestToolDispatcher:
    def _make_dispatcher(self) -> ToolDispatcher:
        caps = AgentCapabilities(
            tuple(
                AgentCapability(cap, cap)
                for cap in (
                    "tool-dispatch",
                    "tool-file-read",
                    "tool-file-write",
                    "tool-file-edit",
                    "tool-file-delete",
                    "tool-list-files",
                    "tool-run-test",
                    "tool-git-status",
                    "tool-git-diff",
                    "tool-bash-exec",
                    "tool-search",
                )
            )
        )
        return ToolDispatcher(
            policy_engine=PolicyEngine(
                allowed_actions=PolicyEngine.REGISTERED_ACTIONS
            ),
            capabilities=caps,
            bash_timeout=10,
        )

    def test_dispatch_file_read(self, tmp_path: Path) -> None:
        (tmp_path / "hello.py").write_text("print('hi')", encoding="utf-8")
        dispatcher = self._make_dispatcher()
        call = ToolCall(id="tc-1", name="file_read", arguments=json.dumps({"path": "hello.py"}))
        result = dispatcher.dispatch(call, workspace=tmp_path, iteration_id="it-1", run_id="run-1")
        assert result.success is True
        assert "hi" in result.output

    def test_dispatch_unknown_tool_raises(self, tmp_path: Path) -> None:
        dispatcher = self._make_dispatcher()
        call = ToolCall(id="tc-1", name="unknown_tool", arguments="{}")
        with pytest.raises(PolicyDeniedError, match="denied"):
            dispatcher.dispatch(call, workspace=tmp_path, iteration_id="it-1", run_id="run-1")

    def test_dispatch_path_violation_raises(self, tmp_path: Path) -> None:
        dispatcher = self._make_dispatcher()
        call = ToolCall(
            id="tc-1", name="file_read", arguments=json.dumps({"path": "../../etc/passwd"})
        )
        with pytest.raises(PathViolationError):
            dispatcher.dispatch(call, workspace=tmp_path, iteration_id="it-1", run_id="run-1")

    def test_dispatch_list_search_and_delete(self, tmp_path: Path) -> None:
        target = tmp_path / "source.py"
        target.write_text("multiply = 6\n", encoding="utf-8")
        dispatcher = self._make_dispatcher()

        listing = dispatcher.dispatch(
            ToolCall(id="tc-list", name="list_files", arguments="{}"),
            workspace=tmp_path,
            iteration_id="it-1",
            run_id="run-1",
        )
        search = dispatcher.dispatch(
            ToolCall(
                id="tc-search",
                name="search",
                arguments=json.dumps({"pattern": "multiply"}),
            ),
            workspace=tmp_path,
            iteration_id="it-1",
            run_id="run-1",
        )
        deleted = dispatcher.dispatch(
            ToolCall(
                id="tc-delete",
                name="file_delete",
                arguments=json.dumps(
                    {
                        "path": "source.py",
                        "expected_sha256": hashlib.sha256(
                            target.read_bytes()
                        ).hexdigest(),
                    }
                ),
            ),
            workspace=tmp_path,
            iteration_id="it-1",
            run_id="run-1",
        )

        assert listing.output == "source.py"
        assert "source.py:1:multiply = 6" in search.output
        assert deleted.success is True
        assert not target.exists()

    def test_dispatch_run_test_returns_structured_result(self, tmp_path: Path) -> None:
        tests = tmp_path / "tests"
        tests.mkdir()
        (tests / "test_value.py").write_text(
            "def test_value():\n    assert 2 + 2 == 4\n",
            encoding="utf-8",
        )
        dispatcher = self._make_dispatcher()
        result = dispatcher.dispatch(
            ToolCall(id="tc-test", name="run_test", arguments="{}"),
            workspace=tmp_path,
            iteration_id="it-1",
            run_id="run-1",
            passed_gates=frozenset(
                {"G0_ENVIRONMENT", "G1_WORKSPACE", "G2_TASK", "G3_EXECUTION"}
            ),
        )

        evidence = json.loads(result.output)
        assert result.success is True
        assert evidence["command"][-2:] == ["pytest", "-q"]
        assert evidence["exit_code"] == 0
        assert evidence["passed"] is True
        assert evidence["tests_run"] == 1

    def test_dispatch_git_status_and_diff_are_real(self, tmp_path: Path) -> None:
        tracked = tmp_path / "tracked.py"
        tracked.write_text("value = 1\n", encoding="utf-8")
        subprocess.run(["git", "init"], cwd=tmp_path, check=True, capture_output=True)
        subprocess.run(
            ["git", "config", "user.name", "DevRelay Test"],
            cwd=tmp_path,
            check=True,
        )
        subprocess.run(
            ["git", "config", "user.email", "devrelay-test@example.invalid"],
            cwd=tmp_path,
            check=True,
        )
        subprocess.run(["git", "add", "tracked.py"], cwd=tmp_path, check=True)
        subprocess.run(
            ["git", "commit", "-m", "initial"],
            cwd=tmp_path,
            check=True,
            capture_output=True,
        )
        tracked.write_text("value = 2\n", encoding="utf-8")
        dispatcher = self._make_dispatcher()

        status = dispatcher.dispatch(
            ToolCall(id="tc-status", name="git_status", arguments="{}"),
            workspace=tmp_path,
            iteration_id="it-1",
            run_id="run-1",
        )
        diff = dispatcher.dispatch(
            ToolCall(id="tc-diff", name="git_diff", arguments="{}"),
            workspace=tmp_path,
            iteration_id="it-1",
            run_id="run-1",
        )

        assert "M tracked.py" in status.output
        assert "-value = 1" in diff.output
        assert "+value = 2" in diff.output

    def test_dispatch_blacklisted_bash_raises(self, tmp_path: Path) -> None:
        dispatcher = self._make_dispatcher()
        call = ToolCall(
            id="tc-1", name="bash_exec", arguments=json.dumps({"command": "git push"})
        )
        with pytest.raises(CommandBlockedError):
            dispatcher.dispatch(
                call,
                workspace=tmp_path,
                iteration_id="it-1",
                run_id="run-1",
                passed_gates=frozenset({
                    "G0_ENVIRONMENT", "G1_WORKSPACE", "G2_TASK", "G3_EXECUTION"
                }),
            )

    def test_schemas_returns_all_registered_tools(self) -> None:
        dispatcher = self._make_dispatcher()
        assert {
            schema["function"]["name"] for schema in dispatcher.schemas()
        } == {
            "file_read",
            "file_write",
            "file_edit",
            "file_delete",
            "list_files",
            "bash_exec",
            "search",
            "run_test",
            "git_status",
            "git_diff",
        }