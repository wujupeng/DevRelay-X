# DRX v0.3.0 Visual Workbench Architecture

**Status:** P0 proposal grounded in the `v0.2.0` source audit. The desktop
framework choice is recorded below; Tauri packaging and Python sidecar
startup remain to be proven in the P1 pilot.

## Decision

Use **Tauri 2 + React + TypeScript + Vite**, with **Monaco Editor** for code
editing and **Mantine** for accessible UI primitives.

Reasons:

- The repository has no tracked frontend framework or desktop shell to preserve.
- The product needs a real Windows window and controlled native project-folder
  selection, not only a browser development page.
- React/TypeScript and Monaco match the user-facing editor/chat requirements
  and permit a future browser client to reuse presentation components.
- The current Windows development environment has Node/npm and Rust/Cargo.
- Tauri provides an explicit native-command boundary and a smaller host than an
  embedded full Node runtime. The renderer will not receive filesystem, shell,
  or credential access by default.

This is an implementation decision for v0.3, not a claim that the framework,
sidecar, or installer is already built. The first P1 milestone must validate
the smallest Windows window, native folder picker, backend health check, and
clean application shutdown before expanding functionality. If Tauri/WebView2
or sidecar packaging fails in that pilot, revisit the decision with measured
evidence rather than silently switching stacks.

## System overview

```text
┌───────────────────────────────────────────────┐
│ Tauri desktop host (Rust)                     │
│ window lifecycle, folder picker, safe IPC,    │
│ backend process lifecycle, secure credential  │
│ handling, event forwarding                    │
└───────────────────────┬───────────────────────┘
                        │ typed Tauri commands/events
┌───────────────────────▼───────────────────────┐
│ React + TypeScript renderer                   │
│ Mantine UI, Monaco, navigation, project UI,   │
│ Chat, task/run views, Git, tests, Evidence    │
│ no Node integration or direct OS/shell access │
└───────────────────────┬───────────────────────┘
                        │ host-mediated API calls
┌───────────────────────▼───────────────────────┐
│ Python Control Plane sidecar                  │
│ versioned FastAPI API, auth, domain services, │
│ SQLite, LocalCodingAgent, policy, evidence,   │
│ gates, runtime factory and scheduler          │
└─────────────┬──────────────────────┬──────────┘
              │                      │ verified HTTPS + Bearer + SSE
              ▼                      ▼
      authorized project       RemoteGpuRuntimeAdapter
      and managed workspace             │
                                        ▼
                              Remote Node Agent -> Ollama
                                               127.0.0.1:11434
```

The Python Control Plane remains authoritative for task/run state, filesystem
authorization, tool policy, tests, Git evidence, audit, and G0-G6 decisions.
The desktop shell owns application lifecycle and a narrow native IPC surface.
The renderer displays state and submits user intent; it cannot set terminal
task state or fabricate runtime/evidence status.

## Component responsibilities

### Tauri host

- Own a single local Control Plane process per application profile and shut it
  down on normal exit.
- Use native dialogs to let the user choose a project directory; pass only the
  selected path to a validating backend command.
- Expose a typed command allowlist for application operations and forward
  durable backend events to the renderer.
- Keep backend bootstrap material and remote credentials out of renderer
  state, URLs, logs, local storage, and command-line arguments.
- Do not expose a generic filesystem, process, or shell command to the
  renderer. Add individual native capabilities only when a reviewed use case
  requires them.

### React renderer

- Own presentation state, navigation, editor tabs, user selections, and
  transient UI state only.
- Render server-backed project/task/run/runtime/Git/test/evidence data.
- Use Monaco for editing; persist changes only through an authorized backend
  file service after dirty-buffer and conflict checks.
- Subscribe to ordered event IDs and recover missed events after reconnect.
- Show unavailable or unsupported actions as disabled/developing; never
  present mocked data as an online model, GPU, successful test, or passing
  gate.

### Python Control Plane

- Provide a versioned API and application-service layer over current domain
  classes. Route handlers validate transport input and delegate; they must not
  duplicate CLI business logic.
- Own per-request SQLAlchemy sessions and per-run service instances.
- Execute Agent runs in managed background workers with bounded concurrency,
  persistent state transitions, cancellation tokens, and durable events.
- Reuse `WorkspaceManager`, `RuntimeFactory`/`RuntimeScheduler`,
  `ToolDispatcher`, `TestRunner`, `GitService`, `EvidenceVerifier`, and
  `GateEngine`.
- Preserve G0-G6 verification. Only the backend Gate Engine can issue an
  accepted decision.

## API and data flow

The Control Plane currently exposes only `GET /` and `GET /health`; all
product-level endpoints below are planned, not existing. Define contracts in
`api-specification.md` after the P0 inventory and before implementing routes.

Candidate groups:

| Resource | Candidate operations |
|---|---|
| Projects | list, create/register, read, update metadata, recent projects |
| Files | list tree, read, save, create/rename/delete with canonical-root checks |
| Tasks | create, list, read, plan preview, explicitly authorize/execute |
| Runs | list, read, cancel, retry where policy permits |
| Runtimes/models/nodes | read-only discovery, model inventory, health and actual metrics |
| Git/tests | scoped status/diff/log; run configured tests and return execution evidence |
| Evidence/gates/audit | read-only, paginated evidence, gate decisions, and audit records |
| Events | ordered task/run event history and streaming subscription |

Task flow:

1. User chooses a local project with the native folder picker.
2. The backend canonicalizes and validates the root; it creates a Project record
   only after explicit user confirmation.
3. The UI requests runtime/model availability from backend discovery. Unknown
   or offline resources remain unavailable, not mocked online.
4. Task creation records objective, acceptance criteria, project, and runtime
   requirements. A preview is not execution authorization.
5. An explicit user action asks the Control Plane to authorize and start the
   run. `LocalCodingAgent` creates a separate managed Git workspace and records
   run identity and state.
6. Run state and sanitized event records are persisted. SSE/IPC carries event
   IDs, sequence, task/run IDs, timestamps, types, and bounded payloads.
7. The UI reconnects with a last-event cursor, fetches missed event history,
   then continues the stream without duplicating already applied events.
8. Tests, Git evidence, and Gate results are read back from persisted backend
   records. UI completion is rendered only after the terminal backend result.

## Real-time events

Model inference SSE is not an Agent lifecycle stream. The Control Plane needs
its own durable event record and route, for example:

```text
GET /api/v1/runs/{run_id}/events?after={event_id}
Accept: text/event-stream
```

Each event carries `event_id`, monotonically increasing per-run sequence,
`event_type`, `task_id`, `run_id`, UTC timestamp, and a typed payload. Persist
events before publishing them. Define retention and payload limits; do not
persist Bearer values, raw environment secrets, or unbounded model output.
Consumers deduplicate by `event_id` and order by sequence. After disconnect,
the client reads missed history before resubscribing. Close the stream after
the terminal event.

Tauri IPC forwards only validated events. A future browser UI can subscribe to
the same authenticated backend event contract over HTTPS/SSE; it must not
depend on Tauri-only state.

## Authorization and security boundaries

- The v0.2 Control Plane has no HTTP authentication. Keep the P1 sidecar bound
  to loopback and require a per-launch local capability/token for API access.
  The token must remain in host-managed memory and never enter renderer storage
  or logs.
- Tauri IPC is an explicit command allowlist. No renderer-facing arbitrary
  path, shell, URL fetch, process spawn, or generic invoke command.
- Project paths are canonicalized at registration and revalidated for every
  file operation. Reject traversal, junction/symlink escape, device paths,
  `.git` internals, and protected secret files. Deletion requires confirmation.
- Agent generation/execution continues in a managed clone by default. Display
  its workspace and source project distinctly.
- Shell/testing operations go through backend policy, blacklist, working
  directory validation, environment filtering, and bounded timeouts. Do not
  expose a persistent unrestricted terminal before a separate policy design.
- Remote GPU calls remain backend-only: trusted CA verification, Bearer
  authentication, expected node identity, SSE job handling, and fail-closed
  behavior. The GPU Node's Ollama endpoint stays at
  `127.0.0.1:11434`; never place its token in frontend code.
- A GUI event cannot mutate evidence or mark a gate PASS. Evidence and Gate
  APIs are read-only to the renderer.
- A future remote/web deployment requires TLS, user identity, authorization,
  CSRF/origin policy as applicable, and audited access. Loopback desktop
  controls are not a substitute for web authentication.

## Cancellation, recovery, and state authority

The current Agent has no per-run cancel method; `LocalCodingAgent.stop()` shuts
down its runtime and is not equivalent to cancelling one run. P3 UI must not
display a working Cancel control until a backend run controller can atomically
signal cancellation, interrupt supported runtime requests, stop owned
subprocesses, persist `CANCELLED`, and collect truthful partial evidence. The
run state machine and Gate rules remain authoritative.

On application restart, the UI re-queries projects, tasks, runs, and the event
cursor from the backend. Renderer memory is never authoritative. The backend
must distinguish active-but-stale runs after a crash and recover them as
failed/blocked or require explicit reconciliation; it must not silently restart
model generation or report success.

## Delivery sequence and unresolved validation

1. **P1 pilot:** bootstrap React/TypeScript + Tauri, show version/backend
   connectivity, native folder picker, navigation and settings. Validate
   close/restart, themes, accessibility basics, and offline behavior.
2. **P2:** project registry, bounded filesystem service, Monaco tabs, save
   conflicts, real Git diff.
3. **P3:** authenticated task/run API, durable events, model selection,
   Agent state, cancellation semantics and real A400 path.
4. **P4-P5:** policy-mediated tools/tests/Git, Evidence/Gate/Audit read views.
5. **P6-P8:** real model/node metrics, reliability, security, and performance.
6. **P9:** signed Windows packaging, sidecar lifecycle, installer/uninstaller,
   upgrade/backup, and clean-machine tests.

Not yet verified: Tauri build/runtime on the target Windows image, WebView2
availability, packaging the Python API as a sidecar, application updater,
code signing, remote web auth, or production A400 GUI E2E.
