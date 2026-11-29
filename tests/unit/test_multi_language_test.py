"""Unit tests for multi-language test detection and execution (T21~T22)."""

import shutil
import subprocess
from pathlib import Path

import pytest

from drx.agent.config import TestConfig
from drx.testing.detector import MultiLanguageTestDetector
from drx.testing.runner import MultiLanguageTestRunner


class TestMultiLanguageTestDetector:
    def test_detect_pytest_from_tests_dir(self, tmp_path: Path) -> None:
        (tmp_path / "tests").mkdir()
        (tmp_path / "tests" / "test_foo.py").write_text("def test(): pass", encoding="utf-8")
        detector = MultiLanguageTestDetector()
        assert "pytest" in detector.detect(tmp_path)

    def test_detect_go_from_go_mod(self, tmp_path: Path) -> None:
        (tmp_path / "go.mod").write_text("module test", encoding="utf-8")
        detector = MultiLanguageTestDetector()
        assert "go" in detector.detect(tmp_path)

    def test_detect_npm_from_package_json(self, tmp_path: Path) -> None:
        (tmp_path / "package.json").write_text(
            '{"scripts": {"test": "jest"}}', encoding="utf-8"
        )
        detector = MultiLanguageTestDetector()
        assert "npm" in detector.detect(tmp_path)

    def test_detect_cargo_from_cargo_toml(self, tmp_path: Path) -> None:
        (tmp_path / "Cargo.toml").write_text("[package]", encoding="utf-8")
        detector = MultiLanguageTestDetector()
        assert "cargo" in detector.detect(tmp_path)

    def test_detect_mvn_from_pom_xml(self, tmp_path: Path) -> None:
        (tmp_path / "pom.xml").write_text("<project></project>", encoding="utf-8")
        detector = MultiLanguageTestDetector()
        assert "mvn" in detector.detect(tmp_path)

    def test_detect_ctest_from_cmake(self, tmp_path: Path) -> None:
        (tmp_path / "CMakeLists.txt").write_text(
            "enable_testing()\nadd_test(test1 test1)", encoding="utf-8"
        )
        detector = MultiLanguageTestDetector()
        assert "ctest" in detector.detect(tmp_path)

    def test_detect_empty_workspace(self, tmp_path: Path) -> None:
        detector = MultiLanguageTestDetector()
        assert detector.detect(tmp_path) == []

    def test_detect_multiple_frameworks(self, tmp_path: Path) -> None:
        (tmp_path / "go.mod").write_text("module test", encoding="utf-8")
        (tmp_path / "tests").mkdir()
        (tmp_path / "tests" / "test_x.py").write_text("pass", encoding="utf-8")
        detector = MultiLanguageTestDetector()
        frameworks = detector.detect(tmp_path)
        assert "go" in frameworks
        assert "pytest" in frameworks


class TestMultiLanguageTestRunner:
    def test_run_pytest_pass(self, tmp_path: Path) -> None:
        (tmp_path / "tests").mkdir()
        (tmp_path / "tests" / "test_pass.py").write_text(
            "def test_ok():\n    assert True\n", encoding="utf-8"
        )
        runner = MultiLanguageTestRunner(TestConfig(framework="pytest"))
        results = runner.run(tmp_path)
        assert len(results) >= 1
        assert any(r.framework == "pytest" for r in results)

    def test_run_unknown_framework_skips(self, tmp_path: Path) -> None:
        runner = MultiLanguageTestRunner(TestConfig(framework="auto"))
        results = runner.run(tmp_path)
        assert len(results) == 0

    def test_run_go_if_available(self, tmp_path: Path) -> None:
        (tmp_path / "go.mod").write_text("module test\n\ngo 1.21\n", encoding="utf-8")
        (tmp_path / "sum_test.go").write_text(
            "package main\nimport \"testing\"\nfunc TestSum(t *testing.T) {}\n",
            encoding="utf-8",
        )
        runner = MultiLanguageTestRunner(TestConfig(framework="auto"))
        results = runner.run(tmp_path)
        go_result = next((r for r in results if r.framework == "go"), None)
        if go_result is not None:
            assert go_result.framework == "go"