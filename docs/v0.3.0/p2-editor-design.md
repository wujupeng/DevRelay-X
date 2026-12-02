# P2 Editor Design

## Editor

The central work area uses `@monaco-editor/react` with Monaco assets bundled
locally under `dist/monaco/vs`; it does not fetch editor assets from a CDN.
The Tauri Content Security Policy permits the local worker mechanism needed by
Monaco. The editor supports multiple open tabs, active-file selection,
dirty-state indicators, a configurable font size, and language selection by
file extension.

Current mappings include Python, JavaScript/JSX, TypeScript/TSX, JSON, YAML,
Markdown, HTML, CSS, SQL, shell, Rust, and XML. TOML files currently use
Monaco's INI tokenizer for basic highlighting; this is not a full TOML
language service. Unknown extensions use plaintext.

## Save and external changes

Ctrl+S (or Cmd+S) and the Save button call the Rust save command. The renderer
retains the last-read SHA-256 as an optimistic concurrency token. On a
successful save, the UI updates the editor buffer from the backend's
read-back result and refreshes Git status. A failed save is surfaced; a
version mismatch marks the file externally changed. The UI polls open files
every 2.5 seconds while the desktop project is active. Reload discards the
current buffer and reads the latest disk content.

Closing a dirty tab or project asks for confirmation. Delete also asks for
confirmation; non-empty directory deletion is refused by the backend.

## Diff

The Git changes view obtains actual status and diff output from the Rust
service's read-only Git commands. It uses Monaco Diff Editor to compare the
saved disk version with the editor buffer for an open file, and can display
real repository changes for the selected file. The renderer does not fabricate
Git status or patch content.

## Limits and validation status

Text reads/writes are limited to 1 MiB. Binary or non-UTF-8 files are refused.
The Rust service preserves UTF-8 BOM and line-ending metadata. Monaco and its
workers are bundled, but a full interactive GUI acceptance of worker startup,
save, external-change prompts, and Diff remains incomplete. Automated UI IPC
tests and Rust service tests cover portions of those flows; they do not
substitute for the remaining desktop E2E.
