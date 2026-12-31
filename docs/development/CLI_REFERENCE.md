# FRONTMAN CLI Reference

The `frontman` command is the main interface for registering repositories and advancing persisted workflows. Commands that read or change project state use the configured PostgreSQL database. Structured records are printed as indented JSON; `doctor` prints a short health summary.

## Commands

| Command | Purpose |
| --- | --- |
| `frontman --version` | Print the installed package version. |
| `frontman init NAME [--repo PATH] [--budget TOKENS]` | Register an existing directory as a project. Defaults: current directory and 100,000 tokens. |
| `frontman list` | List registered projects. |
| `frontman inspect PROJECT_ID` | Show project details, current workflow, approvals, tasks, artifacts, token totals, and latest error. |
| `frontman submit PROJECT_ID IDEA` | Submit a non-empty idea to the project workflow. |
| `frontman run PROJECT_ID` | Advance the workflow and execute ready tasks until a gate or terminal state. |
| `frontman approve GATE_ID [--feedback TEXT]` | Approve a pending gate; feedback is optional. |
| `frontman reject GATE_ID --feedback TEXT` | Reject a pending gate with required review feedback. |
| `frontman tasks PROJECT_ID` | List tasks and their persisted statuses. |
| `frontman artifacts PROJECT_ID [--verify]` | List artifact metadata; `--verify` checks checksums. |
| `frontman status PROJECT_ID` | Print a compact status summary with stage, run state, task counts, tokens, cost estimate, and last error. |
| `frontman logs PROJECT_ID [--limit N]` | List execution and audit logs. `N` is 1–1000 and defaults to 100. |
| `frontman recover PROJECT_ID` | Ask the recovery manager to reconcile persisted workflow and task state. |
| `frontman config` | Show effective non-secret settings and database target identity. |
| `frontman doctor` | Check configuration and database connectivity without printing credentials. |
| `frontman serve [--port PORT]` | Start the optional local Control Center API on `127.0.0.1`; default port is 8000. Requires the `web` extra. |

Project and gate identifiers must be UUIDs. `init` requires an existing directory. The port range is 1–65535. Typer rejects invalid arguments before service execution. FRONTMAN domain errors print a stable error code and concise message to stderr, then exit nonzero.

## Typical workflow

```powershell
frontman doctor
frontman init todo-api --repo .\todo-api --budget 80000
frontman list
frontman submit PROJECT_UUID "Build a small task API"
frontman inspect PROJECT_UUID
frontman approve GATE_UUID --feedback "Reviewed the specification and acceptance criteria"
frontman run PROJECT_UUID
frontman status PROJECT_UUID
frontman tasks PROJECT_UUID
frontman artifacts PROJECT_UUID --verify
```

Replace the example UUID names with the values returned by FRONTMAN. A workflow can pause at approval gates. Inspect the project and resolve the pending gate before asking `run` to continue. Rejection requires feedback and leaves the workflow requiring review or revision.

## Configuration and API

Settings are read from environment variables and `.env`; see [DEVELOPER_GUIDE.md](DEVELOPER_GUIDE.md). `config` intentionally omits secret values. `doctor` checks the configured database connection; it does not validate provider credentials with a live provider request.

The API command binds to loopback and has no authentication. Install it with `python -m pip install -e ".[web]"`. See the [HTTP API reference](API_REFERENCE.md) before connecting a browser client.
