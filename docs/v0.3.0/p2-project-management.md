# P2 Project Management

## Scope and implementation

Project management is implemented in the Tauri 2 desktop host, not as new
Python Control Plane HTTP routes. The renderer uses the explicit Tauri IPC
command allowlist to:

- Open a project through the native folder picker.
- Create a project below a parent selected with the native folder picker.
- Reopen recent projects, switch projects, and set favorites.
- Show the project name, canonical absolute path, detected project type,
  availability, Git repository state, branch, and changed/added/deleted/
  untracked file counts.
- Close the active project and return to the project list.

The project registry and ignored-directory names are persisted in the
per-user Tauri application-data directory. A project is revalidated when
reopened; missing or inaccessible directories are reported unavailable.
Project type detection is a lightweight marker-file heuristic, not a complete
language or build-system detector.

## File explorer

The Explorer reads the selected project's real directory entries through
Tauri IPC. It supports lazy directory expansion, paginated listings, bounded
filename search, refresh, create file/folder, same-parent rename, delete,
copy relative path, and opening UTF-8 text files in the editor. The default
excluded directory names are `.git`, `node_modules`, `.venv`, `venv`,
`__pycache__`, `target`, `dist`, `build`, and `.cache`. Users can configure
additional names; `.git` remains protected.

Directory pages are limited to 500 entries. Search visits at most 20,000
entries and returns at most 500 paths. Excluded directories are filtered from
the tree and search; this is a performance/UI policy, not an authorization
boundary.

## Boundaries and limitations

- The native folder picker is the only project-root selection path exposed by
  the UI. File operations take a registered project ID and a relative path.
- Multiple projects can be registered and selected; the renderer keeps only
  transient active-project and editor-tab state.
- No HTTP API was added for project management.
- Git integration is read-only. This feature does not stage, commit, push,
  merge, or pull.
- Recent-project persistence is covered by a service-recreation test. A full
  desktop close/relaunch and recent-project restoration scenario remains
  unverified.
- Opening the repository itself and displaying its real tree were verified
  in the Windows debug desktop app. Full GUI project-switching and close-with-
  unsaved-changes acceptance remains outstanding; see
  [p2-test-report.md](./p2-test-report.md).
