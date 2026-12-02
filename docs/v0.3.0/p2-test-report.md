# P2 Test Report

## Outcome

**Status: HOLD for full P2 acceptance.** The P2 implementation and automated
checks are present, and a Windows debug desktop session verified opening the
repository and rendering its real `README.md`. Full desktop save/Diff,
external-change, project-restart, and installer acceptance was not completed.
Do not treat this report as a P2 PASS.

## Automated checks

| Check | Result | Evidence |
|---|---|---|
| Rust service unit tests | PASS, 20 tests | `cargo test --manifest-path frontend\src-tauri\Cargo.toml --lib` |
| Frontend tests | PASS, 6 tests | `npm --prefix frontend test` |
| Frontend type-check and production bundle | PASS | `npm --prefix frontend run build` |
| Tauri Rust host check | PASS | `cargo check --manifest-path frontend\src-tauri\Cargo.toml` |
| Tauri debug application build | PASS | `npm --prefix frontend run tauri -- build --debug --no-bundle` built the updated application in an isolated target directory. |
| Installer packaging | NOT RUN | MSI packaging would require WiX; no installer was produced. |
| Production dependency audit | PASS, 0 vulnerabilities | `npm --prefix frontend audit --omit=dev` |

The Rust tests exercise root-scoped operations, traversal/absolute/UNC path
rejection, symlink cases where supported, bounded reads/listings, binary and
oversized file refusal, non-recursive deletion, save conflict detection,
line-ending/BOM preservation, project persistence, ignored directories, and
real Git status/diff. Frontend tests cover the mocked Tauri IPC read/save
interaction; they are not a full desktop E2E.

The initial production audit found a moderate advisory in Monaco's transitive
DOMPurify dependency. `monaco-editor` is now pinned to `0.58.0`; its lockfile
resolves DOMPurify `3.4.17`. The frontend tests and build were rerun after the
update, and the production audit reports zero vulnerabilities.

## Windows desktop observations

The debug Tauri app was launched. The native folder picker selected the
DevRelay-X repository, the real repository tree was displayed, and a real
`README.md` was opened and rendered in Monaco. No screenshot was saved as a
repository artifact.

In a separate isolated temporary Git workspace (`DevRelayXP2E2E`), the UI
created `P2-E2E-SMOKE.md` and opened it as a new editor tab. The editor's
accessibility bridge exposed only a generic proxy value; text input was
reported as unverified, and a fresh screenshot showed the editor still blank.
No save was attempted after that evidence. The test file remains in that
temporary workspace. No claim is made that the following GUI scenarios passed:

- Editing and saving a real file and confirming disk contents.
- Viewing a non-empty Git diff in the desktop UI.
- GUI-level external edit conflict/reload.
- Switching projects and restarting the app to restore recent projects.
- Closing dirty tabs/projects and confirming prompts.
- Full Monaco worker behavior in the shipped desktop package.

## Acceptance matrix

| Scenario | Result | Basis |
|---|---|---|
| E2E-P2-01: open DevRelay-X repository | PASS (partial desktop evidence) | Native picker and real tree observed in debug app. |
| E2E-P2-02: open `README.md` | PASS (partial desktop evidence) | Real Markdown rendered in Monaco. |
| E2E-P2-03: edit and save README | NOT VERIFIED in GUI | Service and IPC tests exist; no desktop disk round-trip was completed. |
| E2E-P2-04: create a test file | PASS (isolated temp workspace) | Tauri UI created and opened `P2-E2E-SMOKE.md`; editor content remains empty and unsaved content was not claimed. |
| E2E-P2-05: view Git diff | NOT VERIFIED in GUI | Real Git status/diff service test passes; GUI scenario outstanding. |
| E2E-P2-06: reject outside-root path | PASS at service-test level | Traversal, absolute, and UNC inputs are rejected by Rust tests. |
| E2E-P2-07: detect external modification | PASS at service-test level | Stale expected hash is rejected; GUI prompt flow outstanding. |
| E2E-P2-08: restart and restore recent projects | PASS at service-test level; GUI NOT VERIFIED | Registry survives service recreation; application close/relaunch not exercised. |

## Security and dependency notes

Rust security tests pass as included in the 20-test suite. Windows junction/
reparse-point behavior and the save check/replace race are not certified.
There is no `.env` or other secret-file denylist; any supported in-root text
file can be opened.

## Evidence locations and remaining work

Commands and source evidence are in the working tree; no standalone screenshot
or complete desktop recording was saved. Before claiming P2 PASS, complete the
remaining GUI acceptance matrix in a controlled desktop session, verify
Windows junction/reparse-point behavior, complete installer validation on a
clean image, and rerun the documented tests after final changes.
