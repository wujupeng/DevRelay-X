import ipaddress
import os
import re
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class RuntimeConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: Literal["http_compatible", "local_gpu", "remote_gpu"] = "http_compatible"
    endpoint: str
    model: str
    timeout_seconds: float = Field(default=120, gt=0, le=1800)
    max_tokens: int = Field(default=4096, gt=0, le=32768)
    temperature: float = Field(default=0.1, ge=0, le=2)
    mode: Literal["local", "remote_gpu"] = "local"
    fallback_on_remote_failure: Literal["local", "fail"] = "fail"
    ca_bundle_file: Path | None = None
    token_env_var: str = "DRX_REMOTE_GPU_TOKEN"
    expected_node_id: str = "Node-002"
    node_id: str | None = None

    @field_validator("ca_bundle_file", mode="before")
    @classmethod
    def expand_ca_bundle_path(cls, value: object) -> object:
        if value is None:
            return None
        return Path(os.path.expandvars(str(value))).expanduser()

    @field_validator("endpoint")
    @classmethod
    def validate_endpoint_format(cls, value: str) -> str:
        parsed = urlsplit(value)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            raise ValueError("runtime endpoint must be an HTTP(S) URL")
        if parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ValueError("credentials must not be embedded in runtime URLs")
        return value

    @field_validator("token_env_var")
    @classmethod
    def validate_token_env_var(cls, value: str) -> str:
        if not re.fullmatch(r"[A-Z_][A-Z0-9_]*", value):
            raise ValueError("token_env_var must be an uppercase environment variable name")
        return value

    @field_validator("node_id")
    @classmethod
    def validate_node_id(cls, value: str | None) -> str | None:
        if value is not None and not value.strip():
            raise ValueError("node_id must not be empty")
        return value.strip() if value is not None else None

    @model_validator(mode="after")
    def validate_endpoint_for_mode(self) -> "RuntimeConfig":
        parsed = urlsplit(self.endpoint)
        host = parsed.hostname
        loopback_hosts = {"localhost", "127.0.0.1", "::1"}
        if self.type == "remote_gpu":
            try:
                port = parsed.port
            except ValueError as error:
                raise ValueError("remote_gpu endpoint must use TCP port 8765") from error
            if parsed.scheme != "https" or parsed.path not in {"", "/"} or port != 8765:
                raise ValueError(
                    "remote_gpu endpoint must be a base HTTPS URL on TCP port 8765"
                )
            try:
                address = ipaddress.ip_address(host or "")
            except ValueError as error:
                raise ValueError("remote_gpu endpoint must use a private IPv4 address") from error
            if address.version != 4 or not address.is_private or address.is_loopback:
                raise ValueError("remote_gpu endpoint must use a private IPv4 address")
            if self.ca_bundle_file is None or not self.ca_bundle_file.is_file():
                raise ValueError("remote_gpu requires an existing trusted CA bundle file")
            if self.max_tokens > 8192:
                raise ValueError("remote_gpu max_tokens cannot exceed the Node API limit of 8192")
        elif self.type == "local_gpu":
            if parsed.scheme != "http" or host not in loopback_hosts:
                raise ValueError("local_gpu must use HTTP on a loopback host")
            if parsed.path not in {"", "/"} or parsed.port != 11434:
                raise ValueError("local_gpu endpoint must be the Ollama base URL on port 11434")
            if self.mode != "local":
                raise ValueError("local_gpu runtime must use local mode")
        elif self.mode == "local":
            if host not in loopback_hosts:
                raise ValueError("runtime endpoint must use a loopback host in local mode")
            if not parsed.path:
                raise ValueError("runtime endpoint must include its generation path")
        elif self.mode == "remote_gpu":
            if not parsed.path:
                raise ValueError("runtime endpoint must include its generation path")
            if host in loopback_hosts:
                return self
            try:
                addr = ipaddress.ip_address(host or "")
            except ValueError as error:
                raise ValueError(
                    "remote_gpu endpoint must use an IP address, not a hostname"
                ) from error
            if not addr.is_private:
                raise ValueError("remote_gpu endpoint must use a private IP address")
        return self

    @field_validator("model")
    @classmethod
    def require_model_name(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("runtime model must be configured")
        return value.strip()


def resolve_runtime_node_id(config: RuntimeConfig) -> str:
    if config.type == "remote_gpu":
        return config.expected_node_id
    if config.type == "local_gpu":
        return config.node_id or "local-gpu"
    return config.node_id or f"{config.type}:{config.endpoint}"
