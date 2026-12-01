import json
from pathlib import Path


class MultiLanguageTestDetector:
    def detect(self, workspace: str | Path) -> list[str]:
        root = Path(workspace)
        detected: list[str] = []
        pytest_config = root / "pyproject.toml"
        pytest_configured = (root / "pytest.ini").is_file() or (
            pytest_config.is_file()
            and "[tool.pytest" in pytest_config.read_text(
                encoding="utf-8",
                errors="ignore",
            )
        )
        has_python_tests = any(root.glob("test*.py")) or any(
            root.glob("*_test.py")
        ) or any(root.glob("tests/test*.py")) or any(root.glob("tests/**/*.py"))
        if pytest_configured or has_python_tests:
            detected.append("pytest")
        if (root / "go.mod").is_file():
            detected.append("go")
        package_json = root / "package.json"
        if package_json.is_file():
            try:
                package = json.loads(package_json.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                package = {}
            scripts = package.get("scripts", {}) if isinstance(package, dict) else {}
            if isinstance(scripts, dict) and isinstance(scripts.get("test"), str):
                detected.append("npm")
        if (root / "Cargo.toml").is_file():
            detected.append("cargo")
        if (root / "pom.xml").is_file():
            detected.append("mvn")
        cmake_file = root / "CMakeLists.txt"
        if cmake_file.is_file():
            cmake_source = cmake_file.read_text(encoding="utf-8", errors="ignore")
            if "enable_testing" in cmake_source or "add_test" in cmake_source:
                detected.append("ctest")
        return detected
