# Relay Protocol

A relay moves a task from one Agent to another. It must remain tied to task and
evidence identifiers. YAML schemas under `protocols/` define the initial envelopes.

## Remote GPU inference

`RemoteGpuRuntimeAdapter` submits an authenticated JSON request to
`POST /api/v1/inference`. The request carries `request_id`, `model`, `prompt`,
`max_tokens`, `temperature`, and `timeout_seconds`; the response must identify
the same request and include a valid `job_id`.

The adapter then opens
`GET /api/v1/jobs/{job_id}/stream` with `Accept: text/event-stream`. It accepts
`started`, `token`/`delta`, `complete`/`completed`, and `error` events. Successful
generation requires a `COMPLETED` terminal job record whose request ID, job ID,
model, backend, mock flag, and response agree with the submission and streamed
text. HTTP 200 without that terminal record is not a successful inference.
TLS certificate verification and Bearer authentication remain enabled; there
is no polling or mock fallback.

The repository's `windows_gpu_node` implementation is currently mock-only and
exposes `GET /api/v1/jobs/{job_id}` rather than the SSE stream route. Its tests
cannot establish compatibility with a deployed Node that implements this
contract, and contract tests do not constitute real GPU inference evidence.
