# DevRelay-X Workbench

The v0.3.0 desktop workbench is a Tauri 2 and React application. It is being
built alongside the immutable v0.2.0 backend baseline.

## Requirements

- Node.js 24+
- Rust stable toolchain
- Windows WebView2 Runtime
- Python environment with the repository dependencies for the local API

## Start the desktop shell

From this directory:

```powershell
npm install
npm run tauri dev
```

In another PowerShell window, the existing development API can be started on
loopback:

```powershell
python -m uvicorn drx.api:app --host 127.0.0.1 --port 8000
```

The workbench checks `GET /health` through the native Tauri command. The P1
bridge accepts only an unauthenticated HTTP loopback URL and does not store API
keys or credentials.

## Current scope

P1 provides the desktop shell, navigation, resizable panels, theme and language
preferences, local settings persistence, and a real backend health check.
Project browsing, editing, task execution, Agent chat, runtime inventory,
terminal execution, Evidence queries, and Python sidecar lifecycle management
are not implemented yet; the UI labels these areas as in development and does
not fabricate project, model, or task data.

Run frontend checks with `npm test` and `npm run build`. Rust bridge tests can be
run from `src-tauri` with `cargo test`.
