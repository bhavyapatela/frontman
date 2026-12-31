# FRONTMAN CLI Reference

The entry point is `frontman`. Commands use the configured PostgreSQL database and emit JSON for structured records.

## Commands

```text
frontman init NAME [--repo PATH] [--budget TOKENS]
frontman list
frontman inspect PROJECT_ID
frontman submit PROJECT_ID IDEA
frontman run PROJECT_ID
frontman approve GATE_ID [--feedback TEXT]
frontman reject GATE_ID --feedback TEXT
frontman tasks PROJECT_ID
frontman artifacts PROJECT_ID [--verify]
frontman status PROJECT_ID
frontman logs PROJECT_ID [--limit N]
frontman recover PROJECT_ID
frontman config
frontman doctor
frontman serve --port 8000
```

`init` registers an existing repository. `submit` advances the workflow with a new idea. `run` continues a persisted workflow and executes ready tasks until it reaches a gate or terminal state. `approve` and `reject` resolve a gate by UUID; rejection requires feedback. `artifacts --verify` checks stored artifact checksums. `recover` asks the recovery manager to reconcile saved workflow and task state.

`config` reports non-secret settings only. `doctor` checks configuration and database connectivity. Neither command prints credentials.

`serve` starts the optional local Control Center API on `127.0.0.1`. Install `.[web]` first. The default port is `8000`.

## Examples

```powershell
frontman doctor
frontman init todo-api --repo .\todo-api --budget 80000
frontman list
frontman submit 00000000-0000-0000-0000-000000000000 "Build a small task API"
frontman status 00000000-0000-0000-0000-000000000000
frontman approve 00000000-0000-0000-0000-000000000000 --feedback "Looks good"
frontman run 00000000-0000-0000-0000-000000000000
```

Replace the example UUIDs with IDs returned by FRONTMAN. Workflow commands may stop at approval gates; inspect the project and pending gates before continuing.

## Configuration and errors

Settings are loaded from environment variables and `.env`; see [DEVELOPER_GUIDE.md](DEVELOPER_GUIDE.md). FRONTMAN errors are rendered with a stable error code and a concise message. Invalid UUIDs and invalid option values are rejected by the CLI before service execution.
