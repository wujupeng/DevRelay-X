# Local Agent E2E

The integration test `tests/integration/test_local_agent_e2e.py` creates a real
local Git repository from the calculator fixture. A deterministic test runtime
returns a patch based on the cloned source; the production path then validates and
applies that patch, executes the fixture's real pytest suite, creates a local
workspace commit, records Git/test evidence, and runs all seven gates. A separate case verifies actual test failure
produces Gate FAIL. The deterministic runtime is defined only in the test module;
production uses the configurable loopback HTTP adapter under `drx/runtime`.
Another integration case removes `runtime.generate` from the allowlist and proves
that policy denial blocks the AgentRun before generation is called. These tests
do not create production acceptance records.

`tests/integration/test_live_agent_e2e.py` is an opt-in real-model test. Set
`DRX_LIVE_RUNTIME_ENDPOINT` to a loopback-compatible chat-completion URL and
`DRX_LIVE_MODEL_ID` to the served model ID, then run
`pytest -q tests/integration/test_live_agent_e2e.py`. It skips when either
variable is unset. The test verifies a real model-generated change, pytest,
local commit, Evidence, and all seven Gate results; keep the runtime on loopback
and use an SSH tunnel when it runs on another host.

## Remote GPU runtime contract

`drx init --runtime-type remote_gpu` creates a secret-free configuration
template for the Node HTTPS API. Set `runtime.ca_bundle_file` to an approved CA
bundle and provision the configured `runtime.token_env_var` through the process
environment. `drx config validate` validates the URL, model, bounds, token
environment-variable name, and CA file without contacting the node.

The remote adapter uses HTTPS with certificate verification and Bearer
authentication. It submits a job to `POST /api/v1/inference`, then consumes the
job's actual `text/event-stream` from `GET /api/v1/jobs/{job_id}/stream`.
Request/job identity and the final job status are validated; runtime failures
do not fall back to local or mock inference. The Node defaults to
`inference_backend: mock`; selecting `ollama` explicitly makes it call only its
own `127.0.0.1:11434` Ollama API. The isolated backend and stream tests use
transport fakes and do not establish that a GPU or a production node is
available.

Use `drx runtime list`, `health`, `models`, `metrics`, and `test` to inspect the
configured runtime. `drx init --runtime-type local_gpu` configures only the
loopback Ollama API; it does not expose port 11434 to the LAN. Runtime pools can
combine this local adapter with Remote GPU nodes. Selection probes model
availability and observed resource data, and Evidence records the selected node,
selection metrics, and any explicitly attempted re-selections. A remote
candidate must report `mock=false`; failures do not fall back to mock inference.

`test` runs a synthetic prompt on the primary configured runtime and prints
metadata, not generated content. Unit and contract tests use isolated transports;
they do not contact the `.2` or `.3` machines and are not a real A400 acceptance
result.
