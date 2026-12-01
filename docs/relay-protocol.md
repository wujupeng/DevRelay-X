# Relay Protocol

A relay moves a task from one Agent to another. It must remain tied to task and
evidence identifiers. YAML schemas under `protocols/` define the initial envelopes.

## Remote GPU inference contract (v1)

The console calls only the authenticated Node HTTPS API on TCP 8765. Ollama is
private to the Node process at `http://127.0.0.1:11434`; it is never a console
endpoint.

`POST /api/v1/inference/stream` accepts an `InferenceRequest` JSON object and
requires `Authorization: Bearer ...`. A successful response is
`Content-Type: text/event-stream`. Each event has one JSON object in `data:`:

- `started`: `request_id`, `node_id`, `model`, `mock`,
  `inference_backend`, `transport`, `stream`, and `started_at`.
- `token`: `request_id` and `delta`.
- `completed`: `request_id`, `status=completed`, `mock`,
  `inference_backend`, `started_at`, `ended_at`, and optional `usage`.
- `error`: `request_id` and `error_classification`; it never includes secrets
  or a backend exception body.

The request ID must match in every event. A stream without `completed` is not
successful. The client sends `POST /api/v1/inference/{request_id}/cancel` when
an active stream is cancelled or interrupted. Backend, model, timeout, and
connection errors remain explicit. The adapter does not fall back implicitly;
the Agent scheduler may make a bounded, evidenced selection of another
registered runtime that satisfies the task requirements. Remote mock candidates
are excluded by default.

`GET /api/v1/capabilities` reports `mock`, `inference_backend`,
`max_concurrent_jobs`, and `max_context_tokens`. For Ollama, context capacity is
read from `/api/show` on the Node's loopback interface. An unavailable or
unreported context value remains null and carries `context_probe_error`.
`GET /api/v1/metrics` reports active work and observed GPU devices, including
available/total VRAM and utilization when the local hardware probe provides
them. These are node resource observations, not proof that a particular
inference used the GPU.

The legacy queued JSON inference routes remain available for compatibility.
They are not used to implement or simulate SSE.
