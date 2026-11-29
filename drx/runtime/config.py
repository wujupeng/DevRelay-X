import ipaddress
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class RuntimeConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: Literal["http_compatible"] = "http_compatible"
    endpoint: str
    model: str
    timeout_seconds: float = Field(default=120, gt=0, le=1800)
    max_tokens: int = Field(default=4096, gt=0, le=32768)
    temperature: float = Field(default=0.1, ge=0, le=2)
    mode: Literal["local", "remote_gpu"] = "local"
    fallback_on_remote_failure: Literal["local", "fail"] = "fail"

    @field_validator("endpoint")
    @classmethod
    def validate_endpoint_format(cls, value: str) -> str:
        parsed = urlsplit(value)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            raise ValueError("runtime endpoint must be an HTTP(S) URL")
        if parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ValueError("credentials must not be embedded in runtime URLs")
        if not parsed.path:
            raise ValueError("runtime endpoint must include its generation path")
        return value

    @model_validator(mode="after")
    def validate_endpoint_for_mode(self) -> "RuntimeConfig":
        host = urlsplit(self.endpoint).hostname
        loopback_hosts = {"localhost", "127.0.0.1", "::1"}
        if self.mode == "local":
            if host not in loopback_hosts:
                raise ValueError("runtime endpoint must use a loopback host in local mode")
        elif self.mode == "remote_gpu":
            if host in loopback_hosts:
                return self
            try:
                addr = ipaddress.ip_address(host)
            except ValueError:
                raise ValueError("remote_gpu endpoint must use an IP address, not a hostname")
            if not addr.is_private:
                raise ValueError("remote_gpu endpoint must use a private IP address")
        return self

    @field_validator("model")
    @classmethod
    def require_model_name(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("runtime model must be configured")
        return value.strip()
