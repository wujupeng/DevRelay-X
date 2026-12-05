"""D3-P1-02: NodeConfig legacy-field compatibility.

Covers old (51f9f4d-era) -> new field mapping, conflict rejection, explicit model
requirement for the real Ollama backend, and preservation of Mock/Ollama identity.
No network, no production config, no service is touched.
"""

import warnings
from pathlib import Path

import pytest

from windows_gpu_node.config import load_config

_MODEL = "qwen2.5-coder:3b"


def _write(tmp_path: Path, text: str, name: str = "config.yaml") -> Path:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


def test_legacy_runtime_backend_is_mapped(tmp_path: Path) -> None:
    path = _write(tmp_path, "runtime_backend: mock\n")
    with pytest.warns(DeprecationWarning, match="runtime_backend"):
        config = load_config(path)
    assert config.inference_backend == "mock"


def test_legacy_ollama_config_reads(tmp_path: Path) -> None:
    path = _write(
        tmp_path,
        "runtime_backend: ollama\n"
        f"ollama_model_id: {_MODEL}\n"
        "ollama_base_url: http://127.0.0.1:11434\n"
        "ollama_context_length: 2048\n"
        "max_output_tokens: 2048\n",
    )
    with pytest.warns(DeprecationWarning):
        config = load_config(path)
    assert config.inference_backend == "ollama"
    assert config.ollama_model_id == _MODEL


def test_new_config_reads_without_deprecation(tmp_path: Path) -> None:
    path = _write(
        tmp_path,
        f"inference_backend: ollama\nollama_model_id: {_MODEL}\n",
    )
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        config = load_config(path)
    assert config.inference_backend == "ollama"
    assert config.ollama_model_id == _MODEL


def test_legacy_and_new_configs_are_equivalent(tmp_path: Path) -> None:
    legacy = _write(
        tmp_path,
        f"runtime_backend: ollama\nollama_model_id: {_MODEL}\n",
        name="legacy.yaml",
    )
    modern = _write(
        tmp_path,
        f"inference_backend: ollama\nollama_model_id: {_MODEL}\n",
        name="modern.yaml",
    )
    with pytest.warns(DeprecationWarning):
        legacy_config = load_config(legacy)
    modern_config = load_config(modern)
    assert legacy_config == modern_config
    assert legacy_config.inference_backend == "ollama"
    assert legacy_config.ollama_model_id == _MODEL


def test_conflicting_backend_fields_are_rejected(tmp_path: Path) -> None:
    path = _write(
        tmp_path,
        f"runtime_backend: mock\ninference_backend: ollama\nollama_model_id: {_MODEL}\n",
    )
    with pytest.raises(
        ValueError, match="conflicting runtime_backend and inference_backend"
    ):
        load_config(path)


def test_legacy_missing_ollama_model_is_rejected(tmp_path: Path) -> None:
    path = _write(tmp_path, "runtime_backend: ollama\n")
    with pytest.raises(ValueError, match="ollama_model_id must be provided explicitly"):
        load_config(path)


def test_new_missing_ollama_model_is_rejected(tmp_path: Path) -> None:
    path = _write(tmp_path, "inference_backend: ollama\n")
    with pytest.raises(ValueError, match="ollama_model_id must be provided explicitly"):
        load_config(path)


def test_non_loopback_ollama_base_url_is_rejected(tmp_path: Path) -> None:
    path = _write(
        tmp_path,
        "runtime_backend: ollama\n"
        f"ollama_model_id: {_MODEL}\n"
        "ollama_base_url: http://0.0.0.0:11434\n",
    )
    with pytest.raises(
        ValueError, match="ollama_base_url is deprecated and must be"
    ):
        load_config(path)


def test_unknown_field_is_rejected(tmp_path: Path) -> None:
    path = _write(tmp_path, "inference_backend: mock\nbogus_field: 1\n")
    with pytest.raises(ValueError):
        load_config(path)


def test_legacy_context_and_max_output_are_ignored(tmp_path: Path) -> None:
    path = _write(
        tmp_path,
        "inference_backend: mock\ncontext: 1024\nmax_output: 512\n",
    )
    with pytest.warns(DeprecationWarning):
        config = load_config(path)
    assert config.inference_backend == "mock"


def test_mock_and_ollama_identity_is_preserved(tmp_path: Path) -> None:
    mock_path = _write(
        tmp_path, "runtime_backend: mock\n", name="mock.yaml"
    )
    with pytest.warns(DeprecationWarning):
        mock_config = load_config(mock_path)
    assert mock_config.inference_backend == "mock"

    ollama_path = _write(
        tmp_path,
        f"runtime_backend: ollama\nollama_model_id: {_MODEL}\n",
        name="ollama.yaml",
    )
    with pytest.warns(DeprecationWarning):
        ollama_config = load_config(ollama_path)
    assert ollama_config.inference_backend == "ollama"
    assert ollama_config.ollama_model_id == _MODEL