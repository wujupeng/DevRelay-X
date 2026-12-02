# DRX v0.3.0 Repository Audit

- **Task:** DRX-V030-WORKBENCH-001
- **Audit date:** 2026-12-02
- **Source baseline:** tag `v0.2.0`, commit `b3d2bafd9ec8de4f473cc395f73c3e420be58b48`
- **Audit branch:** `feature/v0.3.0-visual-workbench`
- **Branch created:** `2026-12-02T14:18:31+08:00` from `v0.2.0`
- **Initial worktree:** clean at the source baseline
- **Baseline tests:** `281 passed, 7 skipped`; the Starlette TestClient emitted one deprecation warning.
- **Scope:** source inspection only. No desktop UI or GUI API is claimed as implemented by this audit.

## Repository shape and entry points

| Area | Current location | Observed responsibility |
|---|---|---|
| Python package and CLI | `pyproject.toml`, `drx/cli/main.py` | `drx` console script; Typer commands initialize SQLite, create tasks, execute Agents, inspect runs/evidence/gates, and inspect configured runtimes. |
| Control-plane HTTP | `drx/api.py` | FastAPI app with only `GET /` and `GET /health`; neither route authenticates. No project/task/run management router exists. |
| GPU Node HTTP service | `windows_gpu_node/app.py` | Separate Node API with Bearer authentication, source allowlisting, request limits, health/capability/metrics/model routes, inference, and job control. It is not the DevRelay-X task API. |
| Domain and persistence | `drx/core/`, `drx/models/`, `drx/storage/` | Task/AgentRun/gate state and SQLAlchemy records on SQLite. `create_database()` registers models, creates tables, and applies local SQLite column additions; no migration framework is configured. |
| Agent and execution | `drx/agent/`, `drx/execution/` | Synchronous `LocalCodingAgent.execute()` orchestrates task state, runtime, workspace, tests, Git, evidence verification, and gate evaluation. |
| Runtime | `drx/runtime/` | `ModelRuntime` protocol, local HTTP/Ollama/remote-GPU adapters, explicit factory, runtime discovery, selection, and metrics. |
| Workspace and tools | `drx/workspace/`, `drx/tools/`, `drx/policy/` | Managed Git clone workspaces; capability/policy-checked file, search, and bounded Bash tool calls. These are Agent internals, not user-project HTTP endpoints. |
| Planning and scheduling | `drx/planner/` | Planner decomposition, dependency DAG validation/topological sorting, and bounded subtask scheduling. |
| Evidence and gates | `drx/evidence/`, `drx/core/gate.py`, `drx/models/evidence.py`, `drx/models/gate.py` | Evidence binding/verification and G0-G6 Gate decisions. PASS is restricted to verified evidence. |
| Context and memory | `drx/context/`, `drx/memory/` | Git-tracked workspace context collection, secret redaction, chunking/retrieval, and optional SQLite-backed memory. |
| Audit | `drx/audit/`, `drx/models/audit.py` | Append-only audit records for registered categories. There is no audit query API or GUI event feed. |
| Tests | `tests/unit/`, `tests/integration/` | Unit and integration coverage for the backend. Live runtime tests are opt-in. Baseline result is recorded above. |
| Frontend | `frontend/README.md` | Reservation only. No tracked frontend package manifest, application source, desktop host, or UI test setup exists at this baseline. |

The current Python entry points are `drx.cli.main:app`, `drx.api:app`, and
`windows_gpu_node.cli:main`. The Windows Node is a separately configured
inference service and must not be mistaken for the DevRelay-X Control Plane.

## Module, reusable interface, and GUI extension audit

| Module | Current implementation | Reusable interface | GUI work still required |
|---|---|---|---|
| Control Plane | Typer CLI, `SessionLocal`, SQLAlchemy records, `LocalCodingAgent` | `drx task create`, `drx agent run`, run/evidence/gate commands; domain services should be extracted from CLI functions before HTTP use | Versioned API routers, request/response schemas, service boundary, lifecycle ownership, local authentication, error mapping, and async task execution |
| Agent | `LocalCodingAgent.execute(session, task_id, branch=...)` | Task prompt, managed workspace, runtime, test runner, Git evidence, `EvidenceVerifier`, `GateEngine` | Start/query/cancel API, persisted status events, safe background execution, and resumable event history |
| Runtime | `RuntimeFactory`, `RuntimeScheduler`, `ModelRuntime` | `identify`, `health_check`, `list_models`, `metrics`, `generate`, `stream_generate`, `cancel` | Read-only control-plane runtime/model/node views and a UI-safe invocation path; credentials stay in backend |
| Workspace | `WorkspaceManager.create`, `collect_context`, `cleanup` | Managed clone, control-repository rejection, safe workspace marker, Git clone identity | User-selected project registration and file service with canonical-root and symlink checks; distinguish source project from managed Agent clone |
| Tool Dispatcher | `ToolDispatcher.dispatch` plus registered executors and `PolicyEngine` | Policy-gated file read/write/edit/search and bounded Bash tools with audit records | GUI actions must call backend services/dispatcher; never expose arbitrary filesystem or shell privileges to renderer |
| Evidence | `EvidenceVerifier`, `AgentEvidence`, `GitEvidence`, `TestEvidence` | Bind evidence to task/run/agent/workspace/commits and test result | Paginated read-only evidence API and safe detail rendering; redact secrets and large/untrusted payloads |
| Gate Engine | `GateEngine.evaluate_gates`, database approval verification | Seven registered gates; persisted decision and gate records | Read-only Gate API/UI. GUI cannot set PASS or synthesize missing evidence |
| Git | `GitService` restricts read commands and optionally commits; CLI has explicit `run merge` | status, HEAD, branch, diff, log, managed local commit | Project/workspace scoped status and diff APIs; stage/commit requires explicit backend policy and confirmation; no implicit push/merge |
| Planner / scheduler | `Planner`, `DependencyGraph`, `SubtaskScheduler` | decomposition result, dependency validation, topological layers, bounded parallelism | Persisted plan/run detail endpoints and event updates; planning changes require reauthorization |
| Persistence | SQLite, SQLAlchemy `SessionLocal`, task/run/evidence/audit records | Existing model graph and transaction/session support | API lifecycle/session discipline, migrations, UI pagination, concurrency control, backup/recovery |
| Audit | `AuditLogger.append` and `append_with_session` | Append-only structured records | Query API with filters and pagination; audit output is not currently streamed or user-attributed |

`Repository` is only a minimal `get`/`add` protocol; it is not a complete
application-service layer. Existing CLI functions contain transaction and
orchestration logic and should not be called directly from FastAPI handlers.
Extract small application services and reuse the domain components instead of
building a parallel task system.

## API findings verified from source

1. `drx/api.py` defines only `/` and `/health`. There is no Control Plane
   authentication, project selection, CORS policy, API version prefix, or GUI
   route at the v0.2.0 baseline.
2. The CLI has runtime inspection commands and task/run/evidence/gate commands,
   but these are local process commands, not HTTP interfaces.
3. `windows_gpu_node/app.py` is a distinct authenticated Node API. It exposes
   health, capabilities, metrics, models, direct inference streaming, queued
   inference, job lookup/cancel, and node drain/resume.
4. The checked-in Windows Node source has `POST /api/v1/inference/stream` and
   `GET /api/v1/jobs/{job_id}`, but no
   `GET /api/v1/jobs/{job_id}/stream` route. The checked-in
   `RemoteGpuRuntimeAdapter` consumes the latter queued-job SSE route and the
   docs describe it as the remote contract. The separately tested Debian Node
   may implement that contract, but this repository's Windows Node does not
   establish it. Add a contract/integration test before claiming the Windows
   Node can serve this adapter path.
5. `AgentRunState` contains `CANCELLED`, but `LocalCodingAgent` has no per-run
   cancellation method. `stop()` shuts down the runtime; it is not a safe
   cancel operation for one executing run.
6. Runtime adapters can stream model output, but there is no durable,
   replayable Control Plane task-event stream. Inference SSE alone does not
   provide Agent/tool/test/Gate progress.
7. `AuditLogger` writes records but has no read/query interface. Evidence and
   gate records are persisted and can be inspected through CLI commands.
8. Local project file operations and an interactive terminal are not exposed
   by the Control Plane API. `ToolDispatcher` is a policy-controlled Agent
   capability, not a general GUI file-server or persistent PTY.

The complete capability-by-capability inventory and proposed API status are in
[api-inventory.md](./api-inventory.md).

## Security and integration constraints

- The Control Plane API currently has no authentication. Do not bind it to a
  LAN interface or expose it to a browser/web deployment as-is.
- The remote runtime must continue to use verified HTTPS/Bearer through the
  backend. Do not move Node credentials into frontend code or browser storage.
- The A400 Ollama endpoint remains loopback-only; the GUI must never call port
  11434 directly.
- Project filesystem operations must be rooted at an explicitly selected,
  canonical project path, revalidated on every operation, and reject symlink
  escape. Current Agent workspaces are separate managed clones.
- Terminal execution must be routed through backend policy and a bounded
  executor. The GUI renderer must not receive arbitrary shell or filesystem
  authority.
- Persisted Gate decisions remain authoritative. UI state and streamed events
  are presentation data, never a source of PASS.

## Baseline and open questions

- `v0.2.0` tag and `origin/main` were both verified at
  `b3d2bafd9ec8de4f473cc395f73c3e420be58b48` before branch creation.
- Branch `feature/v0.3.0-visual-workbench` was created from the tag with a clean
  initial worktree; no push or merge was performed.
- Windows environment observed Node `v24.19.0`, npm `11.17.0`, Rust/Cargo
  `1.99.1`. No tracked frontend framework or desktop shell is present.
- The Tauri/WebView2 runtime, Python sidecar packaging, updater/signing, and
  clean-machine installer have not yet been validated.
- The API authentication model, per-run cancellation semantics, durable event
  retention, and project/workspace authorization policy must be settled before
  implementing routes that mutate state or execute work.
