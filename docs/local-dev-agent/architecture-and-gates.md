# Local Dev Agent — Architecture and Phase Gates

Status: Architecture validation in progress (HOLD for runtime integration).
Target: Windows development host 192.168.2.168.
Repository: DevRelay-X.
Branch: feature/local-dev-agent-mcp-bridge.
Base: main (no changes to main).

## 1. Objective

Allow ChatGPT to invoke a narrowly scoped local development agent on the Windows host, receive real execution results, and require explicit approval for risky mutations.

The acceptance target is a real tool call from ChatGPT to the local host, not a copy/paste command relay.

## 2. Existing capabilities and gaps

The current DevRelay-X Windows GPU Node already provides:
- FastAPI service lifecycle and health/capability endpoints;
- bearer authentication and source-IP allowlisting;
- bounded request size and rate limiting;
- queued jobs, status, cancellation, and streaming;
- TLS-only explicit LAN configuration;
- lifecycle logging and hardware/model telemetry.

It is an inference node, not a development workstation agent. It intentionally exposes no arbitrary shell, project file read/write, Git, or MCP tool interface.

Therefore the Local Dev Agent must be a separate, least-privilege service/package. It may reuse reviewed security primitives and lifecycle conventions, but must not add development execution routes to the GPU inference API.

## 3. Connection decision

### Candidate A — ChatGPT Desktop local MCP app
First candidate to validate on the target Windows host. This avoids inbound internet exposure and keeps the MCP server local. Availability and setup are account/client-feature dependent and must be proven on the installed ChatGPT Desktop build before this route is accepted.

### Candidate B — ChatGPT remote custom MCP connection through Secure MCP Tunnel
Candidate for ChatGPT web when the account/workspace supports custom MCP connections and the tunnel is available. ChatGPT does not directly connect to localhost. The private service must remain private; the tunnel client runs on a host that can reach it. Current OpenAI documentation describes custom MCP support for Business and Enterprise/Edu workspaces; Free-account eligibility is not established.

### Candidate C — External MCP client / separately authorized API client
Fallback for engineering validation only. It can prove MCP protocol behavior but does not satisfy the final ChatGPT-in-ChatGPT acceptance criterion. It must never be reported as ChatGPT integration PASS.

No public inbound port, unauthenticated endpoint, or direct Ollama exposure is permitted.

## 4. Minimal architecture

Windows host (192.168.2.168)
  - Local Dev Agent service (non-administrator account)
  - MCP server adapter (stdio/local first; Streamable HTTP only when needed)
  - policy engine and approval ledger
  - workspace registry (explicitly authorized project roots)
  - audit log with request ID, tool, actor, approval, result, timestamps
  - bounded subprocess runner
  - file/Git adapters

ChatGPT Desktop or supported remote MCP client
  -> authenticated MCP transport
  -> policy/approval layer
  -> allowlisted tool
  -> local workspace
  -> structured result + audit evidence

## 5. Initial tools (read-only first)

Phase 1 probe tools:
- ping(): agent identity, version, protocol, nonce;
- host_info(): OS, hostname, Python version (no secrets);
- workspace_list(): only configured workspace aliases, no arbitrary path traversal;
- git_status(workspace): read-only status and current branch.

Later tools, each separately permissioned:
- file_read / file_search;
- file_write / file_patch (requires approval and workspace backup/diff);
- command_run (fixed command profiles only; no free-form shell by default);
- test_run (registered project test profiles);
- service_status (read-only initially).

No delete, credential access, registry editing, firewall changes, account changes, service restart, deployment, Git push, or merge in MVP.

## 6. Security requirements

- Run as a dedicated standard user, never LocalSystem or Administrator.
- Bind to loopback by default.
- Require strong per-install credentials for HTTP transport; do not log tokens.
- Explicit allowlist of workspace roots; canonicalize paths and reject traversal, junction/symlink escapes, and protected locations.
- Default deny unknown tools, command profiles, and arguments.
- Separate read-only and mutation capabilities.
- Mutations require a one-time approval bound to exact tool arguments and a short expiry.
- Subprocess timeout, output cap, process-tree termination, and concurrency limit.
- Audit all requests and approvals without storing secrets.
- Provide local stop switch and fail-closed behavior.
- No autonomous privilege escalation or silent fallback.

## 7. Phase gates

### G0 — Architecture
PASS only when the ChatGPT Desktop local MCP route or supported remote tunnel route is demonstrated to be available for this account/client. Documentation alone is not runtime proof.

### G1 — Local probe
PASS only when ChatGPT invokes ping() and host_info() on 192.168.2.168 and receives a fresh nonce and matching host identity. A call from another MCP client is not sufficient.

### G2 — Read-only project access
PASS only when ChatGPT calls git_status() against one explicitly authorized test workspace and receives actual local Git state.

### G3 — Controlled mutation
PASS only after a user-approved file patch is applied inside the test workspace, with before/after hashes and diff.

### G4 — Test execution
PASS only when a real local test command runs and its exit code/output are returned by the agent.

Missing entitlement, missing tunnel, or missing desktop support is HOLD, not PASS. A mock response is FAIL for integration acceptance.

## 8. Validation checklist for the target host

Record, do not assume:
- ChatGPT Desktop version and build;
- signed-in account/workspace plan and whether local MCP apps are exposed;
- whether Plugins/Apps settings offer a local MCP app or local server configuration;
- whether the desktop client can discover a local probe server;
- whether a tool invocation reaches the process on 192.168.2.168;
- whether the response includes a generated nonce and correct hostname.

Do not collect or paste API keys, bearer tokens, private certificates, or passwords into issue reports.

## 9. Current decision

Implementation of shell/file mutation is blocked until G0/G1 are proven. The next deliverable is a tiny read-only MCP probe and a target-host validation procedure. No production host configuration, firewall change, public tunnel, or main-branch change is authorized by this document.
