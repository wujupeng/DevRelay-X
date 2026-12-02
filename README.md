# DevRelay-X

**Release v0.2.0** · Python 3.12+

DevRelay-X is a governed AI coding agent and runtime relay. It runs coding tasks
in isolated Git workspaces, routes generation to configured local or remote
models, executes tests, and decides task outcomes from persisted evidence and
policy gates—not from a model's completion claim.

## What it provides

- **Governed Agent runs:** task-scoped workspaces, policy checks, bounded
  execution, test results, Git state, and G0–G6 gate evidence.
- **Runtime choices:** loopback HTTP-compatible models, local Ollama GPU
  inference, and remote GPU Nodes.
- **Remote GPU relay:** trusted HTTPS certificates, Bearer authentication,
  queued inference jobs, SSE result streaming, cancellation, and explicit
  runtime/backend/mock metadata.
- **Fail-closed routing:** a failed remote runtime does not silently fall back
  to a local or mock model.
- **Windows GPU Node:** a separately managed Node service with a safe mock
  default and an opt-in Ollama backend.

The v0.2.0 real A400 acceptance was performed against a specific Debian
Node-002 deployment. See the [P3-REAL-A400-09 report](docs/evidence/P3-REAL-A400-09-ROOT-CAUSE.md)
and its [sanitized evidence bundle](docs/evidence/P3-REAL-A400-09-EVIDENCE.json).
That environment-specific result is not a guarantee that another GPU Node is
deployed or configured.

## Requirements

- Python 3.12 or later
- Git
- A local HTTP-compatible model runtime, local Ollama, or an authorized remote
  GPU Node, depending on the selected runtime

## Install

PowerShell:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
```

Create a generic local configuration from the example:

```powershell
Copy-Item config.example.yaml .drx\config.yaml
```

Or create a runtime-specific configuration:

```powershell
drx init --runtime-type local_gpu
drx init --runtime-type remote_gpu
```

`drx init` initializes the local SQLite database and writes a configuration
template only when the target config file does not already exist. Review the
generated `.drx/config.yaml` before running tasks. Keep Bearer values out of the
configuration file; provide credentials through the configured environment
variable. `.drx/` is ignored by Git.

## Run a coding task

Initialize DevRelay-X, create a task for a Git repository, check the selected
runtime, and run the Agent:

```powershell
drx init
drx task create DRX-DEMO-001 `
  --project-id demo --project-name Demo `
  --repository C:\path\to\your\git\repository `
  --title "Implement example" `
  --objective "Implement the requested change" `
  --acceptance-criterion "Configured tests pass"
drx runtime health
drx agent run DRX-DEMO-001
```

Inspect the persisted run and its decisions:

```powershell
drx run show <run-id>
drx run evidence <run-id>
drx gate show <run-id>
```

Workspaces are isolated from the control repository and retained for review.
When enabled by policy, a passing run can create a local workspace commit;
DevRelay-X does not push, merge, or deploy the task changes.

## Runtime security

The local Ollama runtime is restricted to `127.0.0.1:11434`. Remote GPU
configuration uses HTTPS with certificate validation and Bearer authentication.
The adapter submits `POST /api/v1/inference`, then reads the job's SSE stream
from `GET /api/v1/jobs/{job_id}/stream`. The Node's Ollama service must remain
loopback-only; do not expose port 11434 to the LAN.

The Windows GPU Node also binds to loopback by default, requires Bearer
authentication, and uses `inference_backend: mock` unless Ollama is explicitly
selected. See [Windows GPU Node setup](docs/windows-gpu-node.md) and the
[remote GPU relay protocol](docs/relay-protocol.md) before configuring a
cross-host deployment.

## Development and validation

```powershell
pytest
ruff check .
mypy drx
```

See the [architecture overview](docs/architecture/overview.md),
[runtime configuration](docs/runtime/configuration.md),
[Agent and remote runtime E2E notes](docs/runtime/e2e.md),
[evidence and gates](docs/evidence/model.md), and
[changelog](CHANGELOG.md) for additional detail.
