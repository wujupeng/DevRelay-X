import secrets

from drx.evidence.execution import redact_metadata


def test_runtime_evidence_keeps_real_token_counts_and_redacts_auth_fields() -> None:
    metadata = {
        "runtime_type": "remote_gpu",
        "token_usage": {"prompt_tokens": 12, "completion_tokens": 4},
        "token_env_var": "DRX_REMOTE_GPU_TOKEN",
        "authorization": f"Bearer {secrets.token_urlsafe(32)}",
        "completion_status": "completed",
    }

    redacted = redact_metadata(metadata)

    assert redacted["token_usage"] == {"prompt_tokens": 12, "completion_tokens": 4}
    assert redacted["token_env_var"] == "[REDACTED]"
    assert redacted["authorization"] == "[REDACTED]"
    assert redacted["completion_status"] == "completed"
