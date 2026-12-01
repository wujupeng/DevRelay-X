# Relay Protocol

A relay moves a task from one Agent to another. It must remain tied to task and
evidence identifiers. YAML schemas under `protocols/` define the initial envelopes.

## Remote GPU inference contract

The console calls only the authenticated Node HTTPS API on TCP 8765. Ollama is
private to the Node process at `http://127.0.0.1:11434`; it is never a console
endpoint.

`RemoteGpuRuntimeAdapter` submits an `InferenceRequest` JSON object to
`POST /api/v1/inference` with `Authorization: Bearer ...`. The accepted JSON
response provides both `request_id` and `job_id`; the adapter validates and
retains their association. It then reads the actual `text/event-stream` at
`GET /api/v1/jobs/{job_id}/stream`, using the same Bearer credential.

The job stream uses one JSON object in each `data:` field:

- `token`: `text`, containing the next output chunk.
- `complete`: the final job record, including `request_id`, `job_id`, `model`,
  `status`, `mock`, `inference_backend`, `response`, optional `usage`, and
  completion metrics.
- `error`: an explicit remote error classification, when emitted.

The final job record must match the submitted request and job IDs and report
`status=COMPLETED`; an HTTP 200 response or a terminal `FAILED`, `CANCELLED`, or
`TIMEOUT` job is not successful. A stream ending without a terminal event is
an interruption. The client requests cancellation through
`POST /api/v1/jobs/{job_id}/cancel` when an active stream is cancelled,
interrupted, or times out. This is a real Node SSE endpoint, not polling
presented as streaming.

Backend, model, timeout, and connection errors remain explicit. The adapter
does not fall back implicitly; the Agent scheduler may make a bounded,
evidenced selection of another registered runtime that satisfies the task
requirements. Remote mock candidates are excluded by default.

`GET /api/v1/capabilities` reports `mock`, `inference_backend`,
`max_concurrent_jobs`, and `max_context_tokens`. For Ollama, context capacity is
read from `/api/show` on the Node's loopback interface. An unavailable or
unreported context value remains null and carries `context_probe_error`.
`GET /api/v1/metrics` reports active work and observed GPU devices, including
available/total VRAM and utilization when the local hardware probe provides
them. These are node resource observations, not proof that a particular
inference used the GPU.

The adapter uses the queued JSON submission route with the job SSE route so it
can interoperate with Node deployments that do not expose a direct inference
stream endpoint.
