# FRONTMAN Control Center Capability Matrix

The Control Center is an optional local browser client over the existing `FactoryOrchestrator` and PostgreSQL records. It does not own workflow state or a second database. The current frontend includes dashboard overview, project registry/create, project detail (with checkpoint history, verification evidence, artifact content viewer, and task diff inspection), approvals, logs, recovery, and delivery views.

The API adapter is in `src/frontman/api/app.py`; route payloads and operational limits are documented in [API_REFERENCE.md](API_REFERENCE.md). The service binds to loopback and has no user or role authentication. The frontend polls persisted state; it does not show inferred agent activity.

## Capability matrix

| Feature | Persisted backend support | API and frontend status | Remaining gap |
| --- | --- | --- | --- |
| Dashboard counts and project health | Batched `ProjectRepository.get_overview_aggregates` across `WorkflowRun`, `Task`, `ApprovalGate`, and `TokenUsage` via `FactoryOrchestrator.get_overview()`. | `GET /api/overview`; overview page (`page.tsx`) renders batched totals, active runs, recent logs, and bounded daily token usage chart. | Usage chart is built from a bounded latest-record window (`limit=500`), not an unbounded historical ledger. |
| Project create, list, and inspect | `create_project`, `list_projects`, and `inspect_project`. | `GET/POST /api/projects` and `GET /api/projects/{id}`; browser lists, creates, and opens projects. | No server-side project search or pagination. |
| Idea submission and workflow run | `submit_idea` and `run_project`. | `POST /api/projects/{id}/ideas` and `/run`; browser can submit and run workflows. | Run requests can take time while tasks execute; there is no asynchronous job or event stream. |
| Pipeline stage history | Persisted `WorkflowCheckpoint` records via `WorkflowCheckpointRepository.list_for_project` and `FactoryOrchestrator.list_checkpoints()`. | `GET /api/projects/{id}/checkpoints`; project detail renders current workflow position and persisted checkpoint step/stage history table. | Stage durations and wall-clock transition latencies are not computed or displayed. |
| Tasks and worktree diffs | Task status, claim, branch, worktree, retries, dependencies, and `FactoryOrchestrator.get_task_diff()` / `GitWorktreeManager.get_worktree_diff()`. | `GET /api/projects/{id}/tasks` and `GET /api/projects/{id}/tasks/{task_id}/diff`; project detail renders task rows and expandable diff (`changed_files`, `diff_stat`, bounded `patch`). | No persisted live worker presence or real-time stdout/stderr streaming; merged task worktrees are cleaned up upon final delivery. |
| Approvals | Approval gates and decisions are persisted. | `GET /api/projects/{id}/approvals` and `POST /api/approvals/{gate_id}/decision`; browser can review and resolve gates. | No role-based authorization; anyone able to reach the local service can call its mutation routes. |
| Execution and activity | Execution logs and security audit logs are persisted. | `GET /api/projects/{id}/logs`; browser displays execution and security records. | No SSE/WebSocket publisher; views poll. |
| Verification evidence | `VerificationRunner` and scheduler persist `VERIFICATION_EVIDENCE` artifacts; `FactoryOrchestrator.list_verification_evidence()` parses checks and verifies integrity. | `GET /api/projects/{id}/verification`; project detail renders a dedicated verification evidence panel with decisions, summaries, check return codes, and missing capabilities. | No live streaming output while verification commands are running. |
| Security | Security audit records are persisted and readable through `list_logs(..., security=True)`. | Logs route supports `security=true`; browser displays security records. | No dedicated filtering or export API beyond the current log query. |
| Artifacts and content | Artifact metadata and content are persisted with SHA-256 checksums; `get_artifact()` verifies integrity and returns `ArtifactDetail`. | `GET /api/projects/{id}/artifacts` and `GET /api/projects/{id}/artifacts/{artifact_id}`; project detail shows integrity tags and an expandable artifact content viewer. | No bulk archive download endpoint. |
| Costs and usage | Project inspection exposes token totals and estimated cost; `TokenUsage` persists provider, model, and token counts. | Project usage route returns a bounded latest-record slice; dashboard charts token counts from those real records. | No unbounded historical cost series; individual record costs may be absent. The chart communicates its bounded record window. |
| Recovery and delivery | `recover_project` and `deliver_project`. | POST recovery and delivery routes; browser exposes both actions and displays persisted results. | No background job/event channel for long-running actions. |
| Authentication and permissions | No user, role, or authorization model. | API binds to loopback and permits configured local browser origins. | Keep it local and single-user. CORS is not authentication; do not expose the service on a network. |

## Design constraints

- Keep the HTTP layer as an adapter around `FactoryOrchestrator`, not a second workflow implementation.
- Derive status and metrics from persisted backend records. Do not synthesize worker activity, stage completion, token series, or durations.
- Keep the CLI usable without optional web dependencies.
- Add event streaming only after a reliable event source is defined.
- Treat API and frontend runtime verification separately from static checks. The verification backlog records current evidence and unavailable checks.

## Delivery status

The loopback API (including batched `/api/overview` and read-only checkpoint, verification, artifact-content, and task-diff routes) and the data-backed Next.js Control Center views are implemented. Remaining backend/control-plane gaps are live SSE/WebSocket event streaming, live agent presence, stage duration metrics, unbounded historical cost reporting, and user/role authentication for any non-local deployment. See [VERIFICATION_BACKLOG.md](VERIFICATION_BACKLOG.md) for runtime evidence and outstanding verification.
