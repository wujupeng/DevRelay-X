# P2 Final Acceptance Evidence Manifest

**Result: HOLD — real desktop E2E and persistent screenshots are incomplete.**

| Field | Value |
|---|---|
| Test date | 2026-12-03 |
| Environment | Windows desktop, DevRelay-X Tauri Workbench |
| Branch | `feature/v0.3.0-visual-workbench` |
| Code baseline tested | `86594541c32ea45bfa88ba1e753bc2c12680ceee` |
| Scope | P2 acceptance only; no P3 work |

## Final automation

All requested automated checks passed on the code baseline above:

| Check | Result | Persistent output |
|---|---|---|
| Rust tests | PASS — 20 passed, 0 failed | [rust-tests-and-check.txt](./rust-tests-and-check.txt) |
| `cargo check` | PASS | [rust-tests-and-check.txt](./rust-tests-and-check.txt) |
| Frontend tests | PASS — 6 passed | [frontend-tests-build-audit.txt](./frontend-tests-build-audit.txt) |
| Frontend build | PASS | [frontend-tests-build-audit.txt](./frontend-tests-build-audit.txt) |
| Production dependency audit | PASS — 0 vulnerabilities | [frontend-tests-build-audit.txt](./frontend-tests-build-audit.txt) |
| `git diff --check` | PASS | [git-diff-check.txt](./git-diff-check.txt) |

## GUI E2E matrix

`PASS` describes an observed execution. `HOLD` means required evidence or a
platform-specific safety proof is missing. `NOT VERIFIED` means the scenario
was not executed in the desktop app.

| Scenario | Status | Observed result / gap |
|---|---|---|
| Open DevRelay-X and view its real tree and README | PASS | Tauri displayed the repository root, feature branch, file tree, and README. No persistent screenshot was saved. |
| Monaco edit, Dirty state, Ctrl+S, disk readback | PASS | The identifiable test edit was saved and read back from disk. README was restored byte-for-byte afterward (SHA-256 `C580FC020ECE96D85AFB723C38C14055C40EB1384D85E53918B3D2EC5511C76A`). |
| Real Git status and non-empty diff | PASS | The saved test edit appeared as a real `README.md` modification and non-empty Git diff; the repository was restored afterward. |
| External modification detection and Reload | PASS | The UI displayed the external-change warning; Reload cleared it. After restoring the original README on disk, the UI detected that change and Reload returned the editor to the original content. |
| GUI create/open/edit/save/delete in isolated temporary project | NOT VERIFIED | No GUI file-operation sequence was run. The previously existing temporary directory was inspected and then removed as requested. |
| Full application exit/restart and Recent Project recovery | NOT VERIFIED | No process restart and subsequent Recent Project reopen were performed. |
| Dirty-tab close confirmation | NOT VERIFIED | Not exercised in the desktop app. |
| Windows junction/reparse-point escape attempts | HOLD | Not exercised. Existing [p2-file-security.md](../../p2-file-security.md) explicitly leaves junction/reparse-point and TOCTOU behavior uncertified. |

## Required screenshots

None of the required PNGs were persisted. A Snipping Tool capture showed the
Tauri window during this run, but it was not saved to disk; no substitute image
is presented as evidence.

| Required file | Status |
|---|---|
| `01-project-and-monaco.png` | HOLD — not persisted |
| `02-monaco-dirty.png` | HOLD — not persisted |
| `03-save-success.png` | HOLD — not persisted |
| `04-real-git-diff.png` | HOLD — not persisted |
| `05-external-change.png` | HOLD — not persisted |
| `06-reload-result.png` | HOLD — not persisted |
| `07-recent-project-after-restart.png` | HOLD — not persisted |
| `08-junction-security.png` | HOLD — not persisted |

## Risks and disposition

- GUI execution for Save/Diff and external-change handling was observed, but
  the required durable screenshot set is absent.
- Recent Project persistence across an actual application restart remains
  unverified; the service-recreation unit test is not a GUI substitute.
- Windows junction/reparse-point safety and the documented TOCTOU race remain
  unresolved. Do not claim a Windows filesystem-boundary PASS.
- No source code was changed. The README and temporary test directory were
  restored/cleaned. No PR was created, no push was performed, and `main` was
  not modified.

**P2 Final Acceptance recommendation: HOLD.** Reopen acceptance only after the
missing GUI scenarios are run, the eight screenshots are saved here, and the
Windows junction/reparse-point boundary is either proven or explicitly
accepted as an unresolved risk by the project owner.
