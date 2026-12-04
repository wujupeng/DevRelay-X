# DevRelay-X

**AI software delivery relay, orchestration, governance, and evidence platform.**

**Latest release: v0.2.0**

DevRelay-X turns AI-assisted software development into a controlled, evidence-driven delivery workflow. It coordinates coding agents, model runtimes, isolated Git workspaces, tests, tools, memory/context, scheduling, and governance gates while keeping project state and acceptance decisions under the control plane.

> **Core principle:** an Agent's message, generated diff, successful test command, or Git commit does **not** independently declare a task accepted. Terminal outcomes are determined from persisted evidence and Gate Engine decisions.

## What DevRelay-X Does

- **Local Coding Agent** — executes authorized coding tasks in isolated managed workspaces.
- **Model Runtime abstraction** — separates the Agent from local and remote model backends.
- **Runtime Factory** — creates explicitly configured local or remote GPU runtimes.
- **Planner / Dependency Graph** — decomposes work into subtasks and validates dependencies.
- **Scheduler** — coordinates bounded parallel execution and prevents duplicate task execution.
- **Iteration / Retry** — supports bounded correction loops with per-iteration evidence.
- **Failure Feedback** — feeds verified execution failures back into subsequent iterations.
- **Tool Dispatcher** — provides policy-controlled file, shell, search, and related capabilities.
- **Context Manager** — supports full, retrieval, and summarized context strategies.
- **Memory Store** — supports scoped project/workspace memory with conflict and signature handling.
- **Audit Logger** — records runtime, planner, iteration, tool, policy, memory, context, and gate events.
- **Evidence system** — records execution, tests, Git state, and gate evidence.
- **Gate Engine** — makes PASS / FAIL / BLOCKED decisions from verified evidence.
- **Remote GPU Runtime** — supports authenticated remote inference without exposing Ollama directly.
- **3B model adaptation** — supports structured FILE and INSERT output markers for coding workflows.

## Architecture

    Control Plane
          |
          +-- Planner / Dependency Graph
          +-- Scheduler / Iteration / Retry
          +-- Context / Memory / Audit
          |
          v
      Coding Agent
          |
          +-- Workspace + Git
          +-- Model Runtime Factory
          +-- Tool Dispatcher
          |
          +--------------------+
          |                    |
          v                    v
    Local Runtime        Remote GPU Runtime
          |                    |
          +----------+---------+
                     v
                Test Runner
                     |
                     v
                  Evidence
                     |
                     v
                 Gate Engine
                G0 ... G6
                     |
             PASS / FAIL / BLOCKED

The control plane owns project/task/run state, persistence, evidence, and gate decisions. The Agent coordinates execution but cannot self-declare PASS.

## Governance Model

The Gate Engine evaluates seven gates:

| Gate | Meaning |
| --- | --- |
| G0 | Environment |
| G1 | Workspace |
| G2 | Task |
| G3 | Execution |
| G4 | Test |
| G5 | Git |
| G6 | Evidence |

A gate is:

- true — verified evidence passed.
- false — verified evidence failed.
- null — required evidence is unavailable.

**PASS requires all required gates to have verified evidence.** Missing runtime, task criteria, workspace, tests, Git evidence, or evidence records cannot be silently converted into PASS.

This is intentionally fail-closed.

## Security Boundaries

DevRelay-X is built around explicit authorization boundaries:

- Agents do not own project state or acceptance decisions.
- Gate decisions are controlled by the Gate Engine.
- Unknown policy actions are denied by default.
- Tool capabilities are explicit rather than arbitrary.
- Managed workspaces are isolated from the control repository.
- Workspace-relative path validation protects against path escape and sensitive-file access.
- Shell capabilities are policy-controlled rather than equivalent to unrestricted remote administration.
- Git push, merge, deployment, and other privileged operations are not implicit Agent capabilities.
- Remote GPU inference uses a dedicated authenticated runtime boundary instead of exposing Ollama directly.
- Remote runtime fallback is explicit configuration, not an implicit recovery path.
- Iteration and retry loops are bounded and retain execution evidence.
- Memory and context are scoped so they cannot silently override policy or gate decisions.

## Local Development

### Requirements

- Python 3.12 or later
- Git
- SQLite, included with Python
- A configured HTTP-compatible local model runtime for live generation tests

### Install

    py -3.12 -m venv .venv
    .\.venv\Scripts\Activate.ps1
    python -m pip install -e ".[dev]"
    Copy-Item config.example.yaml .drx\config.yaml

Configure .drx/config.yaml with the intended runtime and model.

Runtime configuration is deliberately restricted: credentials in runtime URLs are rejected, and the standard local runtime path is loopback-only.

### Run a Local Coding Task

    drx init

    drx task create DRX-DEMO-001 \
      --project-id demo \
      --project-name Demo \
      --repository C:\\path\\to\\your\\git\\repository \
      --title "Implement example" \
      --objective "Implement the requested change" \
      --acceptance-criterion "Configured tests pass"

    drx runtime health
    drx agent run DRX-DEMO-001

Inspect the resulting evidence and gate decision:

    drx run show <run-id>
    drx run evidence <run-id>
    drx gate show <run-id>

Managed workspaces are created under ~/.devrelay-x/workspaces by default and retained for review.

## Runtime and Remote GPU

The runtime layer separates the coding Agent from model execution.

Supported runtime concepts include:

- local HTTP-compatible model runtimes;
- explicit runtime factory selection;
- remote GPU runtime adapters;
- health, capability, model, metrics, generation, streaming, and cancellation operations;
- authenticated remote node communication;
- bounded scheduling and resource handling.

For remote GPU deployments, DevRelay-X deliberately does **not** require exposing Ollama's native port to the LAN. A dedicated Node Agent can provide the controlled runtime boundary while Ollama remains loopback-bound on the GPU host.

The current development environment includes an RTX A400 4 GB remote GPU path and a 3B coding-model adaptation. Real GPU inference must be established by runtime evidence; a mock response is not equivalent to real inference.

## Coding Output Protocol

The coding runtime can consume structured model output such as:

    ===FILE: src/example.py===
    print("hello")
    ===ENDFILE===

    ===INSERT: src/example.py===
    # additional code
    ===ENDINSERT===

Workspace mutation remains subject to path validation, Git evidence collection, tests, and the Gate Engine. Structured output does not bypass governance.

## Tools

Tool execution is capability- and policy-controlled.

The v0.2 capability line includes:

- file read;
- file write;
- file edit;
- Bash execution;
- search execution;
- registered tool dispatch;
- policy checks around tool calls;
- protected-file and workspace-boundary validation.

Tool availability is not equivalent to unrestricted system administration. Sensitive files and dangerous operations remain protected by policy.

## Iteration and Failure Recovery

DevRelay-X supports bounded execution loops:

    RUNNING
       |
       +-- test PASS ------> evidence ------> gates
       |
       +-- test FAIL
              |
              v
          ITERATING
              |
              v
        corrected diff
              |
              v
          TEST_PASS
              |
              v
        final Git/Evidence
              |
              v
          Gate Engine

Each iteration is intended to retain:

- iteration number;
- prompt/input association;
- execution result;
- test result;
- evidence;
- final workspace/Git state.

Iteration is a correction mechanism, not an alternative authority for acceptance.

## Planner and Scheduler

The planner represents work as a dependency graph rather than treating a project as one opaque Agent call.

The scheduler supports bounded concurrency and explicit task states such as:

    WAITING -> RUNNING -> COMPLETED
                         +-> FAILED

Dependency cycles and invalid task structures are expected to block execution rather than being silently ignored.

## Evidence and Git

Evidence is a first-class part of the delivery lifecycle.

A typical run tracks:

- task identity and acceptance criteria;
- environment evidence;
- workspace identity;
- runtime identity;
- execution results;
- test results;
- initial/final Git state;
- changed files and diffs;
- commit information when commits are explicitly enabled;
- gate decisions;
- audit events.

A successful test alone is insufficient. Evidence must describe the actual final state being accepted.

The Agent does not implicitly push, merge, or deploy.

## API and CLI

Start the API locally:

    python -m uvicorn drx.api:app --reload

Useful CLI areas include:

    drx runtime ...
    drx node ...
    drx task ...
    drx agent ...
    drx run ...
    drx gate ...
    drx iteration ...
    drx tool ...
    drx memory ...

Use the installed version for the exact command surface:

    drx --help
    drx <command> --help

## Development and Validation

Run the core quality checks:

    python -m pytest -q
    ruff check .
    mypy drx

Governance-sensitive changes should additionally cover:

- Gate Authority and immutable PASS records;
- forged or illegal state transitions;
- evidence/signature binding;
- backward compatibility;
- tool policy enforcement;
- workspace and secret-file protection;
- bounded iteration;
- runtime factory behavior;
- remote GPU failure and fallback behavior;
- planner dependency validation;
- scheduler duplicate-execution prevention;
- memory/context isolation;
- audit-log completeness;
- Git Evidence consistency.

A missing external environment capability should be reported as **HOLD**, not represented as a fabricated PASS. A governance bypass, silent remote fallback, evidence corruption, or policy bypass is a release-blocking defect.

## Project Status

DevRelay-X v0.2.0 is the first formal release of the v0.2 capability line.
The release was validated with 281 passing tests; seven environment-dependent
tests were skipped. The documented P3-REAL-A400-09 acceptance covers the tested
Debian Node-002/A400 deployment only and is not a general deployment guarantee.

See the [P3-REAL-A400-09 root-cause and acceptance report](docs/evidence/P3-REAL-A400-09-ROOT-CAUSE.md)
and [sanitized evidence bundle](docs/evidence/P3-REAL-A400-09-EVIDENCE.json)
for the environment-specific results and limitations.

## Documentation

### Product & Operations

- [Project Guide](docs/project-guide.md)
- [Deployment Manual](docs/deployment/deployment-manual.md)
- [Operations & Troubleshooting Manual](docs/operations/operations-manual.md)
- [Product Highlights](docs/product/product-highlights.md)

### Architecture & Governance

- [Architecture](docs/architecture/overview.md)
- [Security Boundary](docs/security-boundary.md)
- [State Machine](docs/state-machine.md)
- [Evidence Model](docs/evidence-model.md)
- [Remote GPU Acceptance](docs/remote-gpu-node-acceptance.md)


- [Architecture](docs/architecture/overview.md)
- [Runtime Configuration](docs/runtime/configuration.md)
- [Agent and Remote Runtime E2E](docs/runtime/e2e.md)
- [Remote GPU Relay Protocol](docs/relay-protocol.md)
- [Windows GPU Node](docs/windows-gpu-node.md)
- [Evidence Model](docs/evidence/model.md)
- [P3-REAL-A400-09 Acceptance Report](docs/evidence/P3-REAL-A400-09-ROOT-CAUSE.md)
- [Changelog](CHANGELOG.md)

## License

No `LICENSE` file is currently included. Consult the project maintainers for
licensing and redistribution terms before using or redistributing the project.
