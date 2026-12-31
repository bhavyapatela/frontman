# FRONTMAN Control Center Capability Matrix

## Existing foundation

FRONTMAN currently exposes project and workflow operations through `FactoryOrchestrator` and the Typer CLI. The database already persists projects, workflow runs and checkpoints, tasks, approval gates, artifacts, execution logs, token usage, security audit logs, and delivery reports. There is no HTTP service, browser client, user or role model, event stream, or persisted agent registry.

The Control Center must call the existing orchestrator for workflow changes and read persisted records for observability. It must not create a second store or infer successful stages from UI actions.

The first API adapter slice now exists in `src/frontman/api/app.py`: it provides loopback service routes for overview, projects, idea submission, workflow runs, tasks, approvals, artifacts, token-usage records, logs, recovery, and delivery. Token-usage results are read from persisted `TokenUsage` rows and can support a real historical chart. The optional `.[web]` dependencies could not be installed in the current environment because package-index DNS/network access is unavailable, so HTTP runtime verification is pending.

## Capability matrix

| Control Center feature | Existing backend support | HTTP/API support before Control Center | Additional work |
| --- | --- | --- | --- |
| Dashboard counts and project health | Project listing and per-project inspection expose lifecycle, run status, task counts, pending approvals, tokens, costs, and last error | None | Add aggregated read endpoint; all metrics must be derived from returned persisted project records |
| Project create/list/inspect | `create_project`, `list_projects`, `inspect_project` | None | Add HTTP routes and input validation; browser-side search can filter the real project list |
| Submit idea and run workflow | `submit_idea`, `run_project` | None | Add mutation routes; workflow remains in Python backend |
| Pipeline stages | Current persisted workflow stage, run status, checkpoints, artifacts, approval gates | None | Expose current state and checkpoint-backed stage history; do not synthesize stage completion |
| Tasks and parallel workers | Task records include state, claim, branch, worktree, retries, and dependencies | None | Add read endpoint; an agent registry and live worker event feed do not exist |
| Approvals | `list_approvals`, `resolve_approval`; pending state is persisted | None | Add list and resolve routes with server-side gate validation |
| Executions and activity | `list_logs` reads execution logs; security audit logs are also persisted | None | Add execution and security read endpoints; current schema has no event publisher or SSE channel |
| Verification | Verification runs through `VerificationRunner`; outcome/evidence is available through execution details and artifacts | None | Inspect persisted evidence shape and expose it without inventing verification rows |
| Security | `list_logs(..., security=True)` reads persisted security audit logs | None | Add read endpoint and expose severity, decision, reason, and recorded details |
| Artifacts | `list_artifacts` returns metadata and can verify checksums | None | Add list route; artifact content retrieval needs a dedicated orchestrator method before the UI can show contents |
| Costs and usage | Project inspection exposes total tokens and estimated cost; `TokenUsage` persists provider/model and counts | `GET /api/projects/{project_id}/usage` returns a bounded latest-record slice | The overview charts daily token counts from actual usage rows. Cost totals are exposed; cost history is not charted because individual persisted costs may be null |
| Recovery and delivery | `recover_project`, `deliver_project` | None | Add explicit mutation routes and report actual outcomes |
| Authentication and permissions | No user, role, or authorization model exists | None | Initial service must bind to loopback and be documented as single-user local control; do not imply multi-user authorization |
| Live updates | Persisted runs, logs, and checkpoints exist; no event publisher exists | None | Start with polling; add SSE only after defining a durable event source |

## API design constraints

- The HTTP layer is an adapter around `FactoryOrchestrator`, not a second workflow implementation.
- Read endpoints serialize the existing Pydantic summary models and persisted log records.
- Mutations are limited to the orchestrator's existing project, idea, run, approval, recovery, and delivery operations.
- The service must default to loopback binding. It must not claim to provide multi-user access control.
- The first dashboard release uses polling against persisted state. No synthetic agent activity, token series, or stage-duration values are allowed.
- Keep the CLI usable independently of the optional web service and its dependencies.

## Initial delivery order

1. Add and verify the capability-focused HTTP API adapter.
2. Add a separate Next.js application that reads those endpoints and handles loading, empty, and error states.
3. Add dashboard and project views backed by actual API responses.
4. Expand pipeline, approvals, task, execution, security, artifact, recovery, and usage views as their API support is verified.
5. Add SSE only when a reliable persisted event source is available.
