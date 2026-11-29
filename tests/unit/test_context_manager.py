"""Unit tests for context manager chunking and retrieval (T19~T20)."""

import subprocess
from pathlib import Path

import pytest

from drx.context.manager import ContextManager
from drx.context.types import ContextBundle


def _init_git_repo(repo: Path) -> None:
    subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
    subprocess.run(
        ["git", "config", "user.email", "test@test.com"], cwd=repo, check=True, capture_output=True
    )
    subprocess.run(
        ["git", "config", "user.name", "Test"], cwd=repo, check=True, capture_output=True
    )


def _commit(repo: Path) -> None:
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True, capture_output=True)
    subprocess.run(
        ["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True
    )


class TestContextManager:
    def test_collect_small_workspace_full_strategy(self, tmp_path: Path) -> None:
        _init_git_repo(tmp_path)
        (tmp_path / "main.py").write_text("print('hello')", encoding="utf-8")
        _commit(tmp_path)
        manager = ContextManager(chunk_size=8000, strategy="full")
        bundle = manager.collect(tmp_path, max_tokens=32768)
        assert bundle.strategy == "full"
        assert bundle.truncated is False
        assert any("hello" in c.content for c in bundle.chunks)

    def test_chunking_splits_large_file(self, tmp_path: Path) -> None:
        _init_git_repo(tmp_path)
        large_content = "x = 1\n" * 500
        (tmp_path / "big.py").write_text(large_content, encoding="utf-8")
        _commit(tmp_path)
        manager = ContextManager(chunk_size=100, strategy="full")
        bundle = manager.collect(tmp_path, max_tokens=999999)
        assert len(bundle.chunks) > 1

    def test_retrieval_strategy_truncates(self, tmp_path: Path) -> None:
        _init_git_repo(tmp_path)
        for i in range(20):
            (tmp_path / f"file_{i:02d}.py").write_text(f"# content {i}\n" * 100, encoding="utf-8")
        _commit(tmp_path)
        manager = ContextManager(chunk_size=200, window_budget_ratio=0.1, strategy="retrieval")
        bundle = manager.collect(tmp_path, max_tokens=1000)
        assert bundle.truncated is True

    def test_protected_files_are_excluded(self, tmp_path: Path) -> None:
        _init_git_repo(tmp_path)
        (tmp_path / ".env").write_text("SECRET=value", encoding="utf-8")
        (tmp_path / "main.py").write_text("print('ok')", encoding="utf-8")
        _commit(tmp_path)
        manager = ContextManager(strategy="full")
        bundle = manager.collect(tmp_path, max_tokens=32768)
        for chunk in bundle.chunks:
            assert "SECRET=value" not in chunk.content

    def test_dotgit_directory_excluded(self, tmp_path: Path) -> None:
        _init_git_repo(tmp_path)
        (tmp_path / "main.py").write_text("x = 1", encoding="utf-8")
        _commit(tmp_path)
        manager = ContextManager(strategy="full")
        bundle = manager.collect(tmp_path, max_tokens=32768)
        for chunk in bundle.chunks:
            assert ".git" not in chunk.file_path

    def test_query_relevance_ranking(self, tmp_path: Path) -> None:
        _init_git_repo(tmp_path)
        (tmp_path / "auth.py").write_text("def login():\n    pass\n", encoding="utf-8")
        (tmp_path / "utils.py").write_text("def helper():\n    pass\n", encoding="utf-8")
        _commit(tmp_path)
        manager = ContextManager(chunk_size=8000, window_budget_ratio=0.5, strategy="retrieval")
        bundle = manager.collect(tmp_path, max_tokens=32768, query="login auth")
        assert len(bundle.chunks) > 0
        assert bundle.chunks[0].file_path == "auth.py"