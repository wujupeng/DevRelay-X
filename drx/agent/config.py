from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from drx.runtime.config import RuntimeConfig, resolve_runtime_node_id


class WorkspaceConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    root: Path = Path.home() / ".devrelay-x" / "workspaces"
    allow_control_repository: bool = False


class TestConfig(BaseModel):
    __test__ = False

    model_config = ConfigDict(extra="forbid")

    framework: Literal["auto", "pytest", "unittest", "go", "npm", "cargo", "mvn", "ctest"] = "auto"
    timeout_seconds: int = Field(default=600, gt=0, le=7200)


class SecurityConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    allow_local_commit: bool = True
    allow_remote_push: Literal[False] = False


class AgentConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    name: str


class IterationConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    max_iterations: int = Field(default=10, gt=0, le=50)
    runtime_retry: int = Field(default=3, gt=0, le=10)


class ToolsConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    bash_timeout_seconds: int = Field(default=30, gt=0, le=600)


class ContextConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    chunk_size: int = Field(default=8000, gt=0, le=65536)
    window_budget_ratio: float = Field(default=0.7, gt=0, le=1)
    strategy: Literal["full", "retrieval", "summary"] = "retrieval"


class SchedulerConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    max_parallel: int = Field(default=4, gt=0, le=16)


class MemoryConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    budget_chars: int = Field(default=4000, gt=0, le=65536)


class AppConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    agent: AgentConfig
    runtime: RuntimeConfig
    runtime_nodes: list[RuntimeConfig] = Field(default_factory=list)
    workspace: WorkspaceConfig = Field(default_factory=WorkspaceConfig)
    test: TestConfig = Field(default_factory=TestConfig)
    security: SecurityConfig = Field(default_factory=SecurityConfig)
    iteration: IterationConfig = Field(default_factory=IterationConfig)
    tools: ToolsConfig = Field(default_factory=ToolsConfig)
    context: ContextConfig = Field(default_factory=ContextConfig)
    scheduler: SchedulerConfig = Field(default_factory=SchedulerConfig)
    memory: MemoryConfig = Field(default_factory=MemoryConfig)

    @model_validator(mode="after")
    def validate_runtime_nodes(self) -> "AppConfig":
        identifiers: set[str] = set()
        for runtime in [self.runtime, *self.runtime_nodes]:
            node_id = resolve_runtime_node_id(runtime)
            if node_id in identifiers:
                raise ValueError(f"duplicate runtime node identifier: {node_id}")
            identifiers.add(node_id)
        return self


def load_config(path: str | Path = ".drx/config.yaml") -> AppConfig:
    config_path = Path(path)
    if not config_path.is_file():
        raise FileNotFoundError(f"DevRelay-X config not found: {config_path}")
    with config_path.open(encoding="utf-8") as config_file:
        raw_config = yaml.safe_load(config_file)
    if not isinstance(raw_config, dict):
        raise ValueError("configuration must be a YAML mapping")
    return AppConfig.model_validate(raw_config)
