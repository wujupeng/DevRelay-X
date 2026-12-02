# Changelog

## [0.2.0] - 2026-12-02

### Added

- Governed local coding tasks with isolated Git workspaces, persisted execution
  evidence, policy checks, and G0–G6 gate decisions.
- Local Ollama GPU runtime and resource-aware runtime scheduling.
- Remote GPU Node support using verified HTTPS, Bearer authentication, queued
  inference jobs, and SSE job streams.
- Node job cancellation, bounded execution, explicit backend/mock reporting,
  and evidence for selected runtimes.
- Windows GPU Node with loopback-safe defaults and an opt-in Ollama backend.
- P3-REAL-A400-09 root-cause, stability, and Agent E2E evidence for the tested
  Debian Node-002/A400 deployment.

### Fixed

- Pass configured iteration settings to Agent runs and authorize governed
  retries.
- Recover incomplete generated file blocks and strip surrounding Markdown
  fences before applying generated files.

### Scope notes

- The Windows GPU Node uses mock inference by default; configure Ollama
  explicitly for real model execution.
- The A400 acceptance applies to the documented test environment and does not
  imply that another Node is deployed or ready.
- No production credentials, model response bodies, or private key material are
  included in the repository evidence.
