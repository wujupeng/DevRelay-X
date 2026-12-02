# P3-REAL-A400-09 Root Cause and Acceptance Report

**Result: PASS** for the identified service-stop mechanism, the post-repair stability run, and the final Agent E2E. The systemd user manager was identified as the immediate stop initiator. The original person or process that enabled the duplicate user service remains unknown; this report does not assign individual responsibility.

All timestamps below use `+08:00` unless marked UTC. The sanitized, sample-level evidence is in [P3-REAL-A400-09-EVIDENCE.json](./P3-REAL-A400-09-EVIDENCE.json). No credential values or generated response bodies are included.

## 1. Root cause and timeline

The system-scoped Ollama service owned the loopback Ollama port. A duplicate user-scoped `ollama.service` repeatedly failed to bind that port and retried. The user-scoped Node unit had both `Requires=ollama.service` and `After=ollama.service`; systemd therefore propagated the duplicate service's restart jobs into Node stop/restart operations. This is the evidenced mechanism, not an Adapter cleanup action.

| Time | Evidence |
|---|---|
| 2026-12-02 09:33:43.658 | `systemd --user` (PID 2440, UID 1000) scheduled user-Ollama restart attempt #186; dependency propagation began stopping the Node user unit. |
| 2026-12-02 09:35:13.908 | The Node stop exceeded its 90-second timeout. The user systemd manager sent SIGKILL to PIDs 8881 and 8922; the restart sequence followed. |

The immediate actor and dependency path are supported by the journal timeline. The original enabler could not be determined: auditd was unavailable and the required authentication-log evidence was not available without interactive administrator access. No person or originating command is inferred.

## 2. Repair

The original Node unit was preserved at:

`/home/debian/.config/systemd/user/devrelay-a400-gpu-node.service.p3-real-a400-09.before-20261202T1017.bak`

The repair removed `After=ollama.service` and `Requires=ollama.service` from the user-scoped Node unit, then disabled and stopped the duplicate user-scoped Ollama service. The system-scoped Ollama service, its loopback-only configuration, CUDA setup, firewall, TLS, and Bearer authentication were not changed by this repair.

Post-repair observations during Stage C: Node active with restart count 0; system Ollama active with restart count 0; duplicate user Ollama inactive. A separate lifecycle check during the final Agent run found no Node or Ollama start/stop events and the same zero restart counts.

## 3. Evidence-driven code fixes

Agent E2E retries exposed independent workflow defects, fixed on the development branch:

- `a105cff`: pass configured iteration settings into `LocalCodingAgent`.
- `c351641`: recover generated file blocks when a closing delimiter is omitted.
- `cb034cd`: authorize the governed `iteration-retry` capability.
- `7faec8b`: trim Markdown fence padding around generated files.

The Stage C continuous-inference run used control-plane commit `534f0861085968d01897641534c359b362fc63df`. The final Agent E2E used `7faec8bed22a523b30b5da74df60d1a6ae956d7f`, which includes the fixes above. Each evidence set records its tested revision; these runs are not represented as having used one identical commit.

## 4. Stage C: continuous remote inference stability

The existing Remote GPU adapter performed three sequential real inference requests over HTTPS/SSE to Node-002. All three completed with non-empty responses, `mock=false`, `inference_backend=ollama`, model `qwen2.5-coder:3b`, and a 4096-token output limit.

- Request IDs: `be80d87f-1cd9-47dd-9685-aca7d37a74e5`, `4a25d14f-4554-486a-97a3-d47967130b76`, `c071c872-6c71-4f6e-9da2-f584f73ecb43`.
- GPU monitoring: 110 timestamped samples from 10:43:03 to 10:44:56; peak utilization 99%, peak memory 2071 MiB of 4094 MiB.
- `ollama ps` recorded `qwen2.5-coder:3b` resident at `100% GPU` during inference.
- Node and system Ollama remained active with restart count 0; user Ollama remained inactive. All three requests were GPU-correlated and no monitor errors were recorded.
- `remote_duration_ms` was null. Client wall time is recorded, but no model-only tokens/s is claimed or calculated.

The previous P3-07A loopback-isolation evidence was accepted as directed and was not repeated for this task.

## 5. Stage D: Agent E2E

- Task: `p3-real-a400-09-fibonacci-e2e-retry-6`
- Run: `000ada4c0b8845f3a825a451f73f4646`
- Remote request/job: `11e9f00d-dc0d-49a3-9730-9f6d9cd43e18` / `2c681a4e-4e2c-490b-9315-c7038e7135f4`
- Runtime: Node-002, HTTPS/SSE, `mock=false`, `inference_backend=ollama`, `qwen2.5-coder:3b`; terminal state `completed`, non-empty model output.
- GPU evidence overlapped the request: utilization reached 95–99%, memory 2065–2077 MiB, and `ollama ps` reported the model at `100% GPU`.
- The isolated workspace generated `hello_remote_gpu.py` and `tests/test_hello_remote_gpu.py`. Command: `/home/debian/DevRelay-X/.venv/bin/python -m pytest -q`; result: **1 passed**.
- G0 through G6 all passed. The task created local workspace commit `74f490848fdb697208745c9f0125a55463726c15`; this task-workspace commit was not pushed.
- `drx run show 000ada4c0b8845f3a825a451f73f4646`, executed from `/home/debian/DevRelay-X-worktrees/p3-real-a400`, returned the persisted run with status `completed`.
- During 13:39:25–13:39:45, the Node user unit and system Ollama were active with zero restarts; the duplicate user Ollama was inactive. No lifecycle events were present in that interval.

## 6. Preserved failures

Earlier failed Agent attempts were retained, not deleted. The sanitized evidence bundle lists their run IDs and failure stages. They exposed missing test output, malformed/incompletely delimited generated files, and retry-policy/configuration wiring defects; those defects were addressed before the final successful run. The original failed evidence remains in the private `.drx/evidence` directory on `.3`.

## 7. Commands and evidence locations

The final Agent test command is recorded verbatim above. The remote task protocol was `POST /api/v1/inference`, followed by `GET /api/v1/jobs/{job_id}/stream`; GPU collection used `nvidia-smi` and `ollama ps`. The lifecycle check queried:

```text
systemctl --user show devrelay-a400-gpu-node.service -p ActiveState -p NRestarts
systemctl show ollama -p ActiveState -p NRestarts
journalctl --user -u devrelay-a400-gpu-node.service --since "2026-12-02 13:39:25" --until "2026-12-02 13:39:45" --no-pager -o short-iso
journalctl -u ollama.service --since "2026-12-02 13:39:25" --until "2026-12-02 13:39:45" --no-pager -o short-iso
journalctl --user -u ollama.service --since "2026-12-02 13:39:25" --until "2026-12-02 13:39:45" --no-pager -o short-iso
```

The literal shell-wrapper invocation used to launch the Stage C adapter harness was not retained in its source JSON. It is not reconstructed here. Its request metadata, timestamps, responses' non-empty/hash indicators, all GPU samples, service samples, and Ollama process samples are preserved in the sanitized bundle.

Private source evidence on `.3`:

- `/home/debian/DevRelay-X-worktrees/p3-real-a400/.drx/evidence/p3-real-a400-09-stability-20261202.json`
- `/home/debian/DevRelay-X-worktrees/p3-real-a400/.drx/evidence/p3-real-a400-09-agent-e2e-retry6.json`
- Earlier failed records remain under `/home/debian/DevRelay-X-worktrees/p3-real-a400/.drx/evidence/`.

The tracked JSON companion contains the 110 Stage C GPU samples, service/process samples, all three request records, the 11 final Agent GPU samples, G0–G6, and sanitized summaries of failed runs. It excludes credentials and model response bodies.

## 8. Delivery and security

- Development branch: `p3-real-a400-09-root-cause`.
- PR #2 remains OPEN and unmerged.
- No push to `main` and no merge were performed.
- No password, Bearer token, private key, or secret environment value was recorded in this report or its companion JSON. Previously exposed administrator credentials should be rotated by the administrator.

**Acceptance:** root-cause mechanism identified and repaired; continuous remote inference stability PASS; Agent E2E PASS; tests PASS; G0–G6 PASS. The original enabler of the duplicate user service remains unknown and is explicitly not attributed.
