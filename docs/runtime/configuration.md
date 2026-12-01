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
