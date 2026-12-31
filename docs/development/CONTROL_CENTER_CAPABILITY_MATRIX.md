# FRONTMAN Control Center Capability Matrix

The Control Center is an optional local browser client over the existing `FactoryOrchestrator` and PostgreSQL records. It does not own workflow state or a second database. The current frontend includes dashboard, project, task, approval, activity, security, usage, recovery, and delivery views.

The API adapter is in `src/frontman/api/app.py`; route payloads and operational limits are documented in [API_REFERENCE.md](API_REFERENCE.md). The service binds to loopback and has no user or role authentication. The frontend polls persisted state; it does not show inferred agent activity.

## Capability matrix

| Feature | Persisted backend support | API and frontend status | Remaining gap |
| --- | --- | --- | --- |
| Dashboard counts and project health | Project inspection includes workflow state, task counts, pending gates, token totals, cost estimate, and last error. | `GET /api/overview`; dashboard reads these values and charts token usage returned by the usage API. | Overview currently inspects each project; large registries may need a database aggregation query. Usage is a bounded latest-record window, not a complete ledger. |
| Project create, list, and inspect | `create_project`, `list_projects`, and `inspect_project`. | `GET/POST /api/projects` and `GET /api/projects/{id}`; browser lists, creates, and opens projects. | No server-side project search or pagination. |
| Idea submission and workflow run | `submit_idea` and `run_project`. | `POST /api/projects/{id}/ideas` and `/run`; browser can submit and run workflows. | Run requests can take time while tasks execute; there is no asynchronous job or event stream. |
| Pipeline stages | Persisted current stage, run status, checkpoints, artifacts, and gates. | Project detail displays current workflow stage and status. | No dedicated stage-history or stage-duration API. Do not infer completed stages from UI actions. |
| Tasks and workers | Task records include status, claim, branch, worktree, retries, and dependencies. | `GET /api/projects/{id}/tasks`; project view shows persisted task state. | No persisted agent registry, live worker presence, worktree diff, or event feed. |
| Approvals | Approval gates and decisions are persisted. | `GET /api/projects/{id}/approvals` and `POST /api/approvals/{gate_id}/decision`; browser can review and resolve gates. | No role-based authorization; anyone able to reach the local service can call its mutation routes. |
| Execution and activity | Execution logs and security audit logs are persisted. | `GET /api/projects/{id}/logs`; browser displays execution and security records. | No SSE/WebSocket publisher; views poll. |
| Verification | `VerificationRunner` produces execution evidence and artifacts. | Available through persisted task/log/artifact metadata surfaced in project details. | No dedicated verification endpoint or purpose-built evidence view. |
| Security | Security audit records are persisted and readable through `list_logs(..., security=True)`. | Logs route supports `security=true`; browser displays security records. | No dedicated filtering or export API beyond the current log query. |
| Artifacts | Artifact metadata is persisted; service can verify checksums. | `GET /api/projects/{id}/artifacts`; browser shows metadata and verification state. | No artifact-content download endpoint. |
| Costs and usage | Project inspection exposes token totals and estimated cost; `TokenUsage` persists provider, model, and token counts. | Project usage route returns a bounded latest-record slice; dashboard charts token counts from those real records. | No historical cost chart; individual record costs may be absent. The chart must communicate its limited window. |
| Recovery and delivery | `recover_project` and `deliver_project`. | POST recovery and delivery routes; browser exposes both actions and displays persisted results. | No background job/event channel for long-running actions. |
| Authentication and permissions | No user, role, or authorization model. | API binds to loopback and permits configured local browser origins. | Keep it local and single-user. CORS is not authentication; do not expose the service on a network. |

## Design constraints

- Keep the HTTP layer as an adapter around `FactoryOrchestrator`, not a second workflow implementation.
- Derive status and metrics from persisted backend records. Do not synthesize worker activity, stage completion, token series, or durations.
- Keep the CLI usable without optional web dependencies.
- Add event streaming only after a reliable event source is defined.
- Treat API and frontend runtime verification separately from static checks. The verification backlog records current evidence and unavailable checks.

## Delivery status

The loopback API, persisted token-usage route, and data-backed Next.js dashboard are implemented. Remaining work includes dedicated stage history and verification views, artifact content access, scalable overview aggregation, authorization for any non-local deployment, and live events. See [VERIFICATION_BACKLOG.md](VERIFICATION_BACKLOG.md) for runtime evidence and outstanding verification.
