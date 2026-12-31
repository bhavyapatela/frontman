# FRONTMAN HTTP API Reference

The optional HTTP adapter is implemented in `frontman.api.app` and delegates workflow behavior to `FactoryOrchestrator`. It reads and writes the existing PostgreSQL-backed records; it is not a second workflow engine.

## Start the service

Install the optional API dependencies from the repository root and run the CLI command:

```powershell
python -m pip install -e ".[web]"
frontman serve --port 8000
```

`frontman serve` binds to `127.0.0.1`. OpenAPI documentation is served at `http://127.0.0.1:8000/docs`. The API has no user or role authentication and is intended for a single-user local Control Center. Do not expose it on a network interface.

Browser CORS requests are allowed from `http://localhost:3000` and `http://127.0.0.1:3000`. CORS is a browser policy and is not authentication.

## Routes

| Method | Route | Purpose |
| --- | --- | --- |
| `GET` | `/api/health` | Confirm the HTTP process is responding. This does not ping PostgreSQL. |
| `GET` | `/api/overview` | Batched aggregation (`FactoryOrchestrator.get_overview()`) of persisted project, workflow, task, pending-gate, token, and estimated-cost summaries (falls back to per-project inspection for minimal test stubs). |
| `GET` | `/api/projects` | List registered projects. |
| `POST` | `/api/projects` | Register an existing local repository. |
| `GET` | `/api/projects/{project_id}` | Inspect the project, latest workflow stage/status, task counts, pending gates, artifacts, token totals, cost, and last error. |
| `POST` | `/api/projects/{project_id}/ideas` | Submit an idea to the existing workflow. |
| `POST` | `/api/projects/{project_id}/run` | Continue the persisted workflow. This call can take time while agents execute. |
| `GET` | `/api/projects/{project_id}/tasks` | List task status, branch/worktree metadata, retries, and dependencies. |
| `GET` | `/api/projects/{project_id}/tasks/{task_id}/diff?base_branch=frontman/integration` | Return `TaskDiffSummary` (`changed_files`, `diff_stat`, bounded `patch`, `truncated`) comparing the task branch/worktree against `base_branch` (falls back to `main` if `frontman/integration` is absent). |
| `GET` | `/api/projects/{project_id}/approvals?pending_only=true` | List pending gates; set `pending_only=false` for resolved gates too. |
| `POST` | `/api/approvals/{gate_id}/decision` | Resolve a pending gate. |
| `GET` | `/api/projects/{project_id}/artifacts?verify_checksums=false` | List artifact metadata; `true` asks the artifact service to verify each checksum. |
| `GET` | `/api/projects/{project_id}/artifacts/{artifact_id}?verify_checksum=true` | Return `ArtifactDetail` including persisted artifact `content` and optional SHA-256 `integrity_valid` verification. |
| `GET` | `/api/projects/{project_id}/checkpoints?limit=100` | List persisted `CheckpointSummary` records (`id`, `run_id`, `project_id`, `step_index`, `stage`, `checksum`, `created_at`). `limit` is 1–1000. |
| `GET` | `/api/projects/{project_id}/verification` | List persisted `VerificationEvidenceSummary` records parsed from `VERIFICATION_EVIDENCE` artifacts (`decision`, `summary`, `checks`, `missing_capabilities`, `integrity_valid`). |
| `GET` | `/api/projects/{project_id}/usage?limit=500` | Return the latest persisted token-usage records, in chronological order within the selected window. `limit` is 1–5000. |
| `GET` | `/api/projects/{project_id}/logs?security=false&limit=100` | Read execution logs or, with `security=true`, security audit records. `limit` is 1–1000. |
| `POST` | `/api/projects/{project_id}/recovery` | Run the persisted workflow recovery manager. |
| `POST` | `/api/projects/{project_id}/delivery` | Request final delivery through the existing factory service. |

Project, gate, artifact, and task IDs are UUIDs. Invalid UUIDs, malformed JSON, query constraints (`limit`, non-empty `base_branch`), and request validation errors use FastAPI's standard `422` response.

## Request examples

Register an existing directory:

```json
{
  "name": "todo-api",
  "repo_path": "C:\\work\\todo-api",
  "token_budget": 80000
}
```

Submit an idea:

```json
{
  "idea": "Build a small JSON API for managing todo items"
}
```

Resolve a gate:

```json
{
  "approved": true,
  "feedback": "Reviewed the specification and acceptance criteria"
}
```

Rejecting a gate should include a useful feedback message so the workflow has actionable review context.

## Responses and errors

Routes return JSON representations of existing FRONTMAN Pydantic models (`ProjectSummary`, `OverviewSummary`, `ProjectInspection`, `TaskSummary`, `TaskDiffSummary`, `GateSummary`, `ArtifactSummary`, `ArtifactDetail`, `CheckpointSummary`, `VerificationEvidenceSummary`, `TokenUsageSummary`, `LogEntrySummary`, `RecoveryPlan`, `DeliveryOutcome`). The overview's `active_runs` are runs whose persisted status is `running`; it does not count inferred browser activity.

Domain errors return a JSON `detail` object containing `error_type`, `code`, `message`, `recoverable`, and `context`. Known `*_NOT_FOUND` errors (including `PROJECT_NOT_FOUND`, `ARTIFACT_NOT_FOUND`, `TASK_NOT_FOUND`, and `TASK_WORKTREE_NOT_FOUND`) map to HTTP `404`; other `FrontmanError` values map to `409`. Request validation errors use `422`.

## Current boundaries

- There are no endpoints for user management, role-based authorization, or live agent presence.
- There is no SSE or WebSocket event publisher. The Control Center polls persisted records.
- `/api/health` checks only that the API process answers; use `frontman doctor` to check the configured database connection.
- `GET /api/overview` uses batched SQLAlchemy aggregation (`ProjectRepository.get_overview_aggregates`) across `WorkflowRun`, `Task`, `ApprovalGate`, and `TokenUsage`, avoiding N+1 project inspections.
- The token-usage endpoint returns a bounded record window (`limit` up to 5000). A dashboard chart built from it must label that window and must not imply it is an unbounded ledger.
