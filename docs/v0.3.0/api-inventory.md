# DRX v0.3.0 API Capability Inventory

**Source baseline:** tag `v0.2.0`, commit
`b3d2bafd9ec8de4f473cc395f73c3e420be58b48`.  
**Inventory scope:** the DevRelay-X Control Plane API plus explicitly separate
CLI and Windows GPU Node capabilities. Candidate GUI endpoint groups in the
task brief are not assumed to exist.

## Status definitions

- **EXISTING** — a matching HTTP endpoint is implemented in the named service.
- **EXTEND** — a related domain/CLI/runtime capability exists, but a
  Control-Plane HTTP contract, lifecycle, or GUI-safe integration is missing.
- **NEW** — no matching implementation/API exists.
- **NOT_SUPPORTED** — current semantics do not provide the requested feature;
  do not show it as available until backend support is designed and tested.

For the Control Plane status column, only routes in `drx/api.py` count as
existing HTTP interfaces. The Windows GPU Node is an independent service and
is identified separately.

## Current Control Plane routes

| Method and route | Status | Source behavior |
|---|---|---|
| `GET /` | EXISTING | Returns name and package version. |
| `GET /health` | EXISTING | Returns process-level `{"status":"ok"}`; it does not prove DB, model, or remote Node health. |

No authentication, CORS policy, versioned router, project/task/run router, or
GUI event route exists in `drx/api.py`. Do not bind this app to a LAN or use it
as a browser-facing service without a security design.

## Requested GUI capabilities

| Capability | Control Plane HTTP status | Existing source/behavior | GUI-safe work needed |
|---|---|---|---|
| Project list/create/open/recent | EXTEND | `ProjectRecord`; `drx task create` creates a Project implicitly. No Project CRUD command or HTTP route. | Explicit registration and read APIs; native folder picker; canonical root/identity; recent-project storage. |
| File tree/list/search | NEW | `WorkspaceManager` and context collector enumerate tracked files for Agent context, not arbitrary user browsing. | Root-scoped file service, ignore rules, pagination, symlink/junction defense. |
| File read/save/create/rename/delete | NEW | `ToolDispatcher` has policy-gated Agent file read/write/edit; no GUI file API. | Dedicated project/workspace service, authorization, encoding, optimistic conflict checks, delete confirmation. |
| Task create | EXTEND | `drx task create` writes Project/Requirement/Task records; acceptance criteria required. | Validated request schema, service extraction, idempotency, project authorization. |
| Task list/detail/status | EXTEND | `TaskRecord` persistence; no list/detail HTTP route. | Read API and persisted state/history. |
| Task cancel/pause/resume | NOT_SUPPORTED | `AgentRunState.CANCELLED` exists, but no active-run cancel controller/API. `LocalCodingAgent.stop()` shuts down runtimes. Pause/resume also absent. | Design per-run cancellation, subprocess ownership, transition/evidence handling before exposing controls. |
| Run list/detail | EXTEND | `drx run show` retrieves one `RunRecord` from SQLite. | Paginated API with task/project links and truthful terminal status. |
| Agent list/detail | EXTEND | `drx agent list` lists registered `AgentRecord` identities. | HTTP read endpoint; distinguish configured identity from actual running/healthy Agent. |
| Runtime list/health | EXTEND | CLI `drx runtime list` and `health`; factory/scheduler discovery is implemented. | API wrapper with per-node observed timestamps and error classification. |
| Model list/select/status | EXTEND | Runtime `list_models()` and scheduler inventory; CLI `drx runtime models`. | Backend model registry/selection contract; only observed models can be selectable. |
| Model invocation | EXTEND | Runtime `generate`, `stream_generate`, cancellation, and remote Node adapter exist. No Control Plane task/model HTTP API. | Governed task flow, runtime auth held backend-side, bounded prompt/output and persisted request linkage. |
| Planner/plan view | EXTEND | `Planner`, DAG validation, and `SubtaskScheduler` exist; no persisted GUI plan query API. | Plan preview/persist/read operations and reauthorization for modifications. |
| Agent execution state | EXTEND | `LocalCodingAgent.execute()` synchronously creates/updates persisted run/task/evidence records. | Background run controller and explicit lifecycle endpoint. |
| Real-time task/run logs and events | NEW | Runtime inference streams and append-only `AuditLogger` exist; no durable task event query/replay stream. | Durable event IDs/order, bounded payloads, retention, reconnect cursor and SSE endpoint. |
| Interactive Terminal | NOT_SUPPORTED | `BashExecExecutor` runs one bounded command through `ToolDispatcher`; no persistent PTY or GUI terminal API. | Policy-mediated command sessions, bounded process groups, cwd authorization and cancellation; otherwise label unavailable. |
| Git status/branch/log/diff | EXTEND | `GitService` allows specific read-only commands; `GitEvidenceCollector` records Agent workspace Git evidence. | Project/workspace-scoped read API. Never imply stage/push/merge is present. |
| Git stage/commit/push/merge | NOT_SUPPORTED | Agent can make a policy-enabled local workspace commit; CLI `drx run merge` is explicit. No GUI Git mutation API; no push API. | Explicit, separately authorized actions and audit. Do not add implicit push/merge. |
| Test execution/report | EXTEND | `TestRunner` executes detected tests as part of Agent flow and returns `TestEvidence`. | Standalone authorized test operation, process lifecycle, output streaming, report query. |
| Evidence query/detail | EXTEND | `EvidenceRecord` and `drx run evidence` persist/read execution evidence. | Read-only paginated API with redaction, payload size limits, task/run bindings. |
| G0-G6 gate query | EXTEND | `GateEngine`, `GateRecord`, and `drx gate show` implement verified decisions. | Read-only API; never accept a UI-supplied decision or PASS. |
| Audit query | NEW | `AuditLogger.append`/`append_with_session` write append-only audit records; no read API. | Filtered read API, pagination and user/action correlation. |
| GPU Node status/metrics | EXTEND | `RuntimeScheduler.discover()` and runtime metrics; local node CLI persists a hardware snapshot. | Control Plane polling/read API; show stale/offline states from observations, never fixed sample values. |
| Settings persistence | EXTEND | YAML config is loaded by CLI; no desktop settings store or API. | Per-user secure settings, migration/versioning, secret storage outside renderer config. |
| User identity/authorization | NOT_SUPPORTED | Control Plane HTTP API has no auth. Windows GPU Node separately uses Bearer and source allowlisting. | Desktop-local capability and future user auth before any remote/web exposure. |

## Separate Windows GPU Node API

`windows_gpu_node/app.py` uses `BearerAndSourceMiddleware`; these routes are
Node operations, not project/task management APIs:

| Method and route | Source support |
|---|---|
| `GET /api/v1/health` | EXISTS |
| `GET /api/v1/capabilities` | EXISTS |
| `GET /api/v1/metrics` | EXISTS |
| `GET /api/v1/models` | EXISTS |
| `POST /api/v1/inference/stream` | EXISTS; direct streaming response |
| `POST /api/v1/inference` | EXISTS; queued inference returns HTTP 202 |
| `POST /api/v1/inference/{request_id}/cancel` | EXISTS |
| `GET /api/v1/jobs/{job_id}` | EXISTS; job snapshot/polling |
| `POST /api/v1/jobs/{job_id}/cancel` | EXISTS |
| `POST /api/v1/node/drain` | EXISTS |
| `POST /api/v1/node/resume` | EXISTS |
| `GET /api/v1/jobs/{job_id}/stream` | **NOT IMPLEMENTED in checked-in Windows Node source** |

`RemoteGpuRuntimeAdapter` requests queued-job SSE at
`GET /api/v1/jobs/{job_id}/stream`, and repository documentation describes that
contract. The tests use isolated transports; they do not prove the checked-in
Windows Node route exists. Before a Windows GPU Node can be selected for this
adapter, add and verify the missing route or deliberately align the adapter
and contract. The P3 A400 result is external deployment evidence and does not
change this source inventory.

## Candidate API design order

The following are design targets, not implemented routes:

1. `GET /api/v1/health/ready` and authenticated identity/bootstrap for the
   local sidecar.
2. Projects and authorized project-root registration; then read-only file
   tree/content and Git status/diff.
3. Runtime/model/node read APIs with explicit observation time and error data.
4. Task create/preview, run start, run state/history, and durable run events.
5. Evidence, Gate, Audit, tests, and policy-mediated operations.
6. Per-run cancellation only after the backend controller, process cleanup,
   and failure evidence semantics are covered by tests.

All mutation routes must use typed Pydantic schemas, perform authorization and
state-transition checks server-side, write auditable records, and return
stable error codes. SSE must provide replay and deduplication semantics. Keep
the implementation in shared application services so CLI and GUI cannot
develop divergent task systems.
