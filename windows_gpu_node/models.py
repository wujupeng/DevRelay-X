import hashlib
import json
from dataclasses import dataclass
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

# Completion protocol version. v1 carried no done_reason; v2 requires the
# complete terminal frame to carry done=true and an allowed done_reason.
PROTOCOL_VERSION = 2

# Only a natural stop reason may be treated as a successful coding completion.
# Length-limited or unknown reasons are never successful.
ALLOWED_DONE_REASONS = frozenset({"stop"})


class InferenceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: UUID
    model: str = Field(min_length=1, max_length=128)
    prompt: str = Field(min_length=1, max_length=64_000)
    system_prompt: str | None = Field(default=None, max_length=16_000)
    max_tokens: int = Field(default=2048, ge=1, le=8192)
    temperature: float = Field(default=0.2, ge=0, le=2)
    timeout_seconds: int = Field(default=300, ge=1, le=1800)
    response_format: dict[str, Any] | Literal["json"] | None = None

    @field_validator("response_format")
    @classmethod
    def validate_response_format(
        cls, value: dict[str, Any] | Literal["json"] | None
    ) -> dict[str, Any] | Literal["json"] | None:
        if value is None or value == "json":
            return value
        if not isinstance(value, dict):
            raise ValueError(
                "response_format must be 'json' or a JSON schema object"
            )
        try:
            encoded = json.dumps(value, sort_keys=True, separators=(",", ":"))
        except (TypeError, ValueError) as error:
            raise ValueError(
                "response_format schema must be JSON serializable"
            ) from error
        if len(encoded.encode("utf-8")) > 32768:
            raise ValueError("response_format schema exceeds the 32 KiB limit")
        return value

    def fingerprint(self) -> str:
        payload = self.model_dump(mode="json", exclude={"request_id"})
        encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
        return hashlib.sha256(encoded).hexdigest()


@dataclass(frozen=True, slots=True)
class InferenceResult:
    response: str
    usage: dict[str, int] | None
    mock: bool
    inference_backend: str
    done: bool = False
    done_reason: str | None = None
    completion_status: str = "completed"


@dataclass(frozen=True, slots=True)
class InferenceEvent:
    type: Literal["token", "completed"]
    delta: str = ""
    usage: dict[str, int] | None = None
    mock: bool = False
    inference_backend: str = ""
    done: bool = False
    done_reason: str | None = None
    completion_status: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "type": self.type,
            "delta": self.delta,
            "usage": self.usage,
            "mock": self.mock,
            "inference_backend": self.inference_backend,
            "done": self.done,
            "done_reason": self.done_reason,
            "completion_status": self.completion_status,
        }