# DRX v0.3.0 Visual Workbench Architecture

**Status:** P2 implementation on `feature/v0.3.0-visual-workbench`. The Tauri
desktop now has a local project registry, scoped filesystem/Git commands, and
a Monaco-based editor. Desktop packaging, clean-machine installation, and
Windows junction/TOCTOU behavior are not yet certified.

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

This is the implementation decision for v0.3.0. P1 provides the Windows
Tauri/React shell and local backend health view. P2 adds project and editor
operations through a separate native IPC allowlist; it does not add Agent
execution or change the Python Control Plane HTTP API.

## System overview

```text
┌───────────────────────────────────────────────┐
│ Tauri desktop host (Rust)                     │
│ native folder picker, ProjectService, scoped  │
│ filesystem/Git IPC, backend health check      │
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
The Tauri host owns the P2 project registry and direct user-authorized
project-file operations through a narrow native IPC surface. The renderer
displays state and submits user intent; it cannot set terminal task state or
fabricate runtime/evidence status.

## P2 desktop implementation

The project UI uses native Tauri commands rather than adding unauthenticated
project/file routes to the Python Control Plane. The command allowlist covers
project registration/reopen/favorites, directory listing/search, bounded
UTF-8 file read/save, create/rename/delete, and read-only Git status/diff.
Project paths originate from the native folder picker and are canonicalized
before persistence. File commands accept project IDs and relative paths only.

Project metadata and configurable ignored-directory names are persisted in
Tauri's per-user application data directory. Default ignored names include
`.git`, `node_modules`, `.venv`, `venv`, `__pycache__`, `target`, `dist`,
`build`, and `.cache`; `.git` remains protected even if users edit the ignore
list. File reads and writes are capped at 1 MiB, directory pages at 500
entries, search at 20,000 visited entries/500 results, and displayed Git output
at 4 MiB.

Monaco and its worker assets are bundled locally under `dist/monaco/vs`; no
CDN is required. The renderer stores only editor buffers and preferences.
Saves send the last-read SHA-256 hash and preserve UTF-8 BOM and CRLF/LF
metadata. Git status/diff is read-only. This P2 path does not replace the
Control Plane's managed Agent workspace or permit renderer shell access.

## Component responsibilities

### Tauri host

- Use native dialogs to let the user choose a project directory; the Rust
  project service canonicalizes, validates, and persists the selection.
- Keep project file operations rooted in a capability directory and expose
  typed commands, not a generic filesystem, shell, or process command.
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
  file operation. Reject traversal, absolute/UNC paths, invalid names, `.git`
  internals, and observed symlinks. The project owner can open in-root files;
  no separate `.env`/secret-file denylist is implemented. Deletion requires
  confirmation.
- P2 uses a capability-rooted Rust service, validates every relative component,
  refuses observed symlinks, never recursively deletes directories, bounds
  reads, and rejects stale save hashes. Windows junction and concurrent
  replacement races still require dedicated platform validation.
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
2. **P2:** implemented in the feature branch; see `p2-test-report.md` for
   automated results and remaining desktop acceptance gaps.
3. **P3:** authenticated task/run API, durable events, model selection,
   Agent state, cancellation semantics and real A400 path.
4. **P4-P5:** policy-mediated tools/tests/Git, Evidence/Gate/Audit read views.
5. **P6-P8:** real model/node metrics, reliability, security, and performance.
6. **P9:** signed Windows packaging, sidecar lifecycle, installer/uninstaller,
   upgrade/backup, and clean-machine tests.

Validated in the current Windows session: a debug Tauri build and launch, the
native folder picker selecting the repository, a real root file tree, and
README rendering in Monaco. Not yet verified: MSI/NSIS installer and clean
machine install, Python sidecar packaging, updater, code signing, remote web
auth, or production A400 GUI E2E. Windows junction and exact concurrent
replacement behavior also remain unverified.
