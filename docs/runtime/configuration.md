# Model Runtime

`ModelRuntime` separates identity, capabilities, health, generation, streaming,
capability estimates and shutdown from the Local Agent. The first adapter is a
generic configurable HTTP chat-completion adapter; it has no fixed model/vendor.

Copy `config.example.yaml` to `.drx/config.yaml`, set `runtime.model` and the local
endpoint path, and ensure the runtime listens on loopback. URLs containing
credentials and non-loopback hosts are rejected. The adapter sends no auth headers
and never writes model configuration into evidence except the configured model ID.

`drx runtime list` prints the configured identity. `drx runtime health` checks
connectivity; a successful health request does not guarantee generation works.
Generation output must be a valid workspace-relative unified diff. A complete,
single `diff` Markdown fence is accepted and stripped. Git recalculates incorrect
hunk counts, then normal path, symlink and secret-file validation runs.

## Local Ollama GPU runtime

`drx init --runtime-type local_gpu` creates a loopback-only Ollama configuration
for `http://127.0.0.1:11434`. `RuntimeConfig` rejects other hosts, ports, and
generation paths, so the control plane cannot use Ollama as a LAN endpoint. The
adapter streams native Ollama NDJSON, supports cancellation, and reports GPU
telemetry only when the local `nvidia-smi` probe returns it. Unknown VRAM,
utilization, or context capacity stays unknown rather than being inferred.

## Runtime pool and selection

The required `runtime` entry is the first pool candidate. Add other candidates
as `runtime_nodes`; each entry uses the same validated schema:

```yaml
runtime:
  type: local_gpu
  node_id: workstation-gpu
  endpoint: http://127.0.0.1:11434
  model: qwen2.5-coder:3b
runtime_nodes:
  - type: remote_gpu
    expected_node_id: Node-002
    endpoint: https://192.168.2.2:8765
    model: qwen2.5-coder:3b
    ca_bundle_file: ~/.devrelay-x/trusted-ca.pem
    token_env_var: DRX_REMOTE_GPU_TOKEN
```

Node identifiers must be unique. The scheduler probes health, configured model
availability, resource metrics, and load before selecting a candidate. Optional
`drx agent run` constraints include `--require-gpu`, `--min-vram-gib`,
`--context-tokens`, `--max-latency-ms`, `--model`, and `--runtime-priority`.
The VRAM constraint is minimum observed free VRAM; the latency constraint uses
runtime probe latency, not model inference latency.
Runtime failures may trigger a bounded re-selection of a different eligible
node; failed nodes are excluded for that run, mock remote nodes are never
selected by default, and selection attempts are written to Evidence. If no
eligible node remains, execution fails instead of silently falling back.

`drx runtime metrics` reports normalized resource metrics. Missing or
unsupported measurements remain null; generic HTTP runtimes do not claim GPU
resources.

## Remote GPU runtime

Use `drx init --runtime-type remote_gpu` to create the remote template. Its
`runtime.type` is `remote_gpu`, its endpoint is the Node HTTPS base URL on port
8765, and its model and timeouts are validated by `RuntimeConfig`. A trusted CA
bundle file and a valid `token_env_var` name are required. The token value is
read only from that environment variable and is not included in CLI output or
Evidence. `drx config validate` validates configuration and parses the CA bundle
locally; it does not connect to a node.

Remote mode always fails closed. The legacy `fallback_on_remote_failure` field
is retained for config compatibility but does not permit remote-to-local or
remote-to-mock fallback. `drx runtime test` uses the real configured transport
when explicitly run by an operator; this repository's automated contract tests
use isolated HTTP transports and do not contact production hosts.
