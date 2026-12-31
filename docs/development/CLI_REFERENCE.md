# FRONTMAN CLI Reference

The `frontman` command is the main interface for registering repositories and advancing persisted workflows. Commands that read or change project state use the configured PostgreSQL database.

All data and action commands accept `--format json|text` and default to `--format json` (indented, secret-redacted JSON). `doctor` defaults to `--format text` (`Configuration: OK` / `Database: OK`) and also accepts `--format json` (`DoctorReport`).

## Commands

| Command | Purpose |
| --- | --- |
| `frontman --version` | Print the installed package version. |
| `frontman init NAME [--repo PATH] [--budget TOKENS] [--format json\|text]` | Register an existing directory as a project. Defaults: current directory and 100,000 tokens. Rejects blank `NAME`. |
| `frontman list [--format json\|text]` | List registered projects. |
| `frontman inspect PROJECT_ID [--format json\|text]` | Show project details, current workflow, approvals, tasks, artifacts, token totals, and latest error. |
| `frontman submit PROJECT_ID IDEA [--format json\|text]` | Submit a non-empty idea to the project workflow. |
| `frontman run PROJECT_ID [--format json\|text]` | Advance the workflow and execute ready tasks until a gate or terminal state. |
| `frontman approve GATE_ID [--feedback TEXT] [--format json\|text]` | Approve a pending gate; feedback is optional. |
| `frontman reject GATE_ID --feedback TEXT [--format json\|text]` | Reject a pending gate with required non-empty review feedback. |
| `frontman tasks PROJECT_ID [--format json\|text]` | List tasks and their persisted statuses. |
| `frontman task-diff PROJECT_ID TASK_ID [--base BRANCH] [--format json\|text]` | Inspect the Git diff (`changed_files`, `diff_stat`, bounded `patch`) for a task branch or worktree. `--base` defaults to `frontman/integration` and must be non-empty. |
| `frontman artifacts PROJECT_ID [--verify] [--show ARTIFACT_ID] [--format json\|text]` | List artifact metadata (`--verify` checks checksums), or display a single artifact's full content and integrity state when `--show ARTIFACT_ID` is passed. |
| `frontman artifact-show PROJECT_ID ARTIFACT_ID [--verify/--no-verify] [--format json\|text]` | Show full persisted content and SHA-256 integrity metadata for an artifact (`--verify` defaults to enabled). |
| `frontman history PROJECT_ID [--limit N] [--format json\|text]` | List persisted workflow checkpoints (`step_index`, `stage`, `checksum`, `created_at`). `N` is 1–1000 and defaults to 100. |
| `frontman verification PROJECT_ID [--format json\|text]` | Show persisted verification evidence summaries (`decision`, `summary`, `checks`, `missing_capabilities`, `integrity_valid`). |
| `frontman deliver PROJECT_ID [--format json\|text]` | Execute final project delivery (`frontman/integration` -> `main`, worktree cleanup, and `DeliveryReport` creation) after `final_delivery` gate approval. |
| `frontman status PROJECT_ID [--format json\|text]` | Print a compact status summary with stage, run state, task counts, tokens, cost estimate, and last error. |
| `frontman logs PROJECT_ID [--limit N] [--security] [--format json\|text]` | List execution logs or, with `--security`, security audit logs. `N` is 1–1000 and defaults to 100. |
| `frontman recover PROJECT_ID [--format json\|text]` | Ask the recovery manager to reconcile persisted workflow and task state. |
| `frontman config [--format json\|text]` | Show effective non-secret settings and database target identity. |
| `frontman doctor [--format text\|json]` | Check configuration and database connectivity without printing credentials. Defaults to `--format text`. |
| `frontman serve [--port PORT]` | Start the optional local Control Center API on `127.0.0.1`; default port is 8000. Requires the `web` extra. |

## Validation and error handling

- Project, gate, artifact, and task identifiers must be valid UUIDs.
- Non-empty stripped string validation (`_require_non_empty`) rejects blank values before service execution with `typer.BadParameter` for `init` `NAME`, `submit` `IDEA`, `reject --feedback`, and `task-diff --base`.
- `init` requires an existing directory; `--port` must be 1–65535; `--budget` must be `>= 1`; `--limit` on `history` and `logs` must be 1–1000.
- All CLI payloads and errors pass through `frontman.cli.rendering` (`sanitize_text` / `sanitize_payload`) so credentials, URL passwords, and `SecretStr` values are scrubbed.
- FRONTMAN domain errors print a stable error code and concise message to stderr, then exit nonzero.

## Typical workflow

```powershell
frontman doctor
frontman init todo-api --repo .\todo-api --budget 80000
frontman list --format text
frontman submit PROJECT_UUID "Build a small task API"
frontman inspect PROJECT_UUID --format text
frontman artifacts PROJECT_UUID --verify
frontman artifact-show PROJECT_UUID ARTIFACT_UUID --format text
frontman approve GATE_UUID --feedback "Reviewed the specification and acceptance criteria"
frontman run PROJECT_UUID
frontman history PROJECT_UUID --format text
frontman verification PROJECT_UUID --format text
frontman tasks PROJECT_UUID
frontman task-diff PROJECT_UUID TASK_UUID --base main --format text
frontman approve DELIVERY_GATE_UUID --feedback "Ready to ship"
frontman deliver PROJECT_UUID --format text
frontman status PROJECT_UUID --format text
```

Replace the example UUID names with the values returned by FRONTMAN. A workflow can pause at `spec_arch`, `task_plan`, `high_risk`, or `final_delivery` approval gates. Inspect the project and resolve the pending gate before asking `run` to continue (or `deliver` after `final_delivery` approval). Rejection requires non-empty feedback and leaves the workflow requiring review or revision.

## Configuration and API

Settings are read from environment variables and `.env`; see [DEVELOPER_GUIDE.md](DEVELOPER_GUIDE.md). `config` intentionally omits secret values. `doctor` checks the configured database connection; it does not validate provider credentials with a live provider request.

The API command binds to loopback and has no authentication. Install it with `python -m pip install -e ".[web]"`. See the [HTTP API reference](API_REFERENCE.md) before connecting a browser client.
