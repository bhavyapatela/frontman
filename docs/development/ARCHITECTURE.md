# FRONTMAN Architecture

FRONTMAN is a local-first project workflow coordinator. Its Python package is split into agents, orchestration, persistence, LLM support, workspace controls, verification, CLI rendering, and an optional HTTP/Next.js Control Center.

## Main flow

`FactoryOrchestrator` coordinates project records, read models, and workflow execution. `FrontmanWorkflow` advances the lifecycle through planning and approval stages. The lifecycle state and checkpoints are persisted so the workflow can resume after interruption.

The factory flow is:

1. A user registers a repository and submits an idea.
2. `PlannerAgent`, `ArchitectAgent`, and `TaskPlannerAgent` produce versioned artifacts and a dependency graph. When `PlannerAgent` returns `AgentStatus.NEEDS_INPUT`, `FrontmanWorkflow` records a `clarification_requested` execution log entry and preserves `REQUIREMENTS`/`SPEC` artifact + `GATE_SPEC_ARCH` routing for human review.
3. Approval gates (`spec_arch`, `task_plan`, `high_risk`, `final_delivery`) pause the workflow for human review.
4. `TaskScheduler` claims ready tasks and runs implementation in isolated Git worktrees.
5. `VerificationRunner` checks each task; `SecurityReviewerAgent` scans changes and can block work or trigger a `GATE_HIGH_RISK` approval.
6. `IntegrationCoordinator` serializes integration onto `frontman/integration`, checks the merged result, and rolls back a failing merge.
7. A final delivery approval is required before `deliver_project` merges `frontman/integration` to `main`, cleans up merged task worktrees, and persists a `DeliveryReport`.

## Agents & LLM resilience

- `PlannerAgent` turns an idea into requirements and a product specification.
- `ArchitectAgent` creates architecture artifacts.
- `TaskPlannerAgent` creates a dependency-aware task plan and rejects invalid cycles.
- `ImplementerAgent` applies file edits in a task worktree.
- `VerifierAgent` evaluates task acceptance criteria and records evidence.
- `SecurityReviewerAgent` scans changes and records findings, including secrets, unsafe calls (`shell=True`, `eval`, `exec`, `pickle.loads`, `os.system`, `yaml.unsafe_load(...)`, `yaml.load(...)` without `SafeLoader`/`CSafeLoader`), parent directory traversal, `.env` references, and UNC path references (`\\server\share` / `//server/share`).
- `DeliveryCoordinatorAgent` prepares the final delivery report.
- `BaseAgent` provides shared context, provider invocation, repair, and execution metadata.

`FactoryOrchestrator` wires `CircuitBreaker` at a **single layer**—passing it to `BudgetedLLMClient` while keeping `GroqAdapter(..., circuit_breaker=None)` inside `FactoryOrchestrator`. This prevents double-counting failures across layers and prevents `HALF_OPEN` single-probe self-deadlock, while releasing token-budget reservations on failure and exposing telemetry via `CircuitBreaker.snapshot()` and `FactoryOrchestrator.circuit_breaker_status()`. Direct `GroqAdapter(circuit_breaker=...)` usage remains supported for standalone callers.

## Persistence & Control Center read models

SQLAlchemy models and repositories use PostgreSQL. Alembic migrations define the schema. Projects, tasks, artifacts, approval gates, workflow runs, checksummed checkpoints, execution logs, security audit records, token usage, budget reservations, and delivery reports are persisted. Database test setup is required to use `TEST_DATABASE_URL`; do not point migration or integration tests at a development database.

Artifacts are versioned by project and type and carry canonical SHA-256 checksums. Workflow checkpoint checksums are validated during recovery. `RecoveryManager` reconciles persisted task and workflow state (including `GATE_HIGH_RISK` / `blocked` tasks and missing integration worktrees) and fails closed when checkpoint integrity cannot be established.

`FactoryOrchestrator` and `frontman.db.repositories` provide persisted read models for the CLI and Control Center:

- `OverviewSummary` (`OverviewTotals`, `OverviewActiveRun`): batched via `ProjectRepository.get_overview_aggregates` (windowed latest `WorkflowRun` + `GROUP BY` queries across `Task`, `ApprovalGate`, and `TokenUsage`), avoiding N+1 project inspections.
- `ArtifactDetail`: full artifact `content` alongside optional SHA-256 integrity verification.
- `CheckpointSummary`: persisted stage history via `WorkflowCheckpointRepository.list_for_project`.
- `VerificationEvidenceSummary`: parsed verification decisions, checks, and missing capabilities from `VERIFICATION_EVIDENCE` artifacts.
- `TaskDiffSummary`: task branch/worktree diff (`changed_files`, `diff_stat`, bounded `patch`) delegated to `GitWorktreeManager.get_worktree_diff` (with `TASK_WORKTREE_NOT_FOUND` mapping to HTTP `404`).

## Isolation, worktrees, and security

- `WorkspaceManager`: constrains file access to the project workspace, resolves segments safely against symlinks and secret patterns, and explicitly rejects UNC paths (`\\...`, `//...`) with `WorkspaceBoundaryError` before filesystem resolution.
- `SafetyPolicy`: classifies shell commands before `CommandRunner` executes them; blocks shell metacharacters, secret patterns, destructive Git flags, PowerShell variants (`powershell`, `pwsh`) and encoded-command flags (`-e`, `-ec`, `-enc`, `-encodedcommand`, `/enc`, `/encodedcommand`), and UNC path arguments without misclassifying normal URLs.
- `GitWorktreeManager`: serializes worktree-mutating Git operations (`create_worktree`, `remove_worktree`, `cleanup_merged_worktrees`, `ensure_integration_branch`) with a process-wide `threading.Lock` keyed by resolved `repo_root`, makes `create_worktree` crash-safe and idempotent (pruning stale metadata, re-attaching existing `frontman/task-<id>` branches, removing empty stale directories, and failing closed on unexpected files), and computes `WorktreeDiffSummary` (committed + uncommitted + untracked changes, falling back from `frontman/integration` to `main` when needed).
- Optional `DockerIsolationRunner` provides a container execution hook when enabled.

These controls reduce risk but do not replace OS permissions, database access controls, or human review of approval gates.

## CLI rendering and Local Control Center

`src/frontman/cli/rendering.py` centralizes secret-safe output formatting (`OutputFormat.JSON` and `OutputFormat.TEXT`) through `sanitize_text`, `sanitize_payload`, `render_error`, `render_doctor_report`, and `render_output` (with specialized text renderers for inspections, checkpoints, verification evidence, artifact details, task diffs, logs, recovery plans, and delivery outcomes).

The optional HTTP adapter in `frontman.api.app` calls the same `FactoryOrchestrator` used by the CLI and serializes Pydantic summaries and persisted log records. `frontman serve` binds to `127.0.0.1`; the API has no user authentication or role model. The Next.js Control Center polls persisted API routes for overview, project detail (including checkpoint history, verification evidence, artifact content viewer, and task diff inspection), approvals, and logs. Live SSE/WebSocket events, live agent presence, stage durations, and unbounded historical cost series are not implemented.

```mermaid
flowchart LR
    CLI[Typer CLI + rendering.py] --> Factory[FactoryOrchestrator]
    Browser[Next.js Control Center] --> API[Local HTTP adapter]
    API --> Factory
    Factory --> Workflow[Workflow and agents]
    Factory --> Repos[Repositories]
    Repos --> DB[(PostgreSQL)]
    Workflow --> Workspace[Git worktrees, SafetyPolicy, Verification]
    Workspace --> Repos
```

## Verification state

Verification evidence is mixed and must be reported by check rather than as a single status using the 5-state taxonomy (`IMPLEMENTED`, `STATIC_VERIFIED`, `RUNTIME_VERIFIED`, `INTEGRATION_VERIFIED`, `BLOCKED`). See [VERIFICATION_BACKLOG.md](VERIFICATION_BACKLOG.md) for current captured checks, `mypy src/` status, and unavailable external runtime dependencies (`TEST_DATABASE_URL`, optional `[web]`, and `frontend/node_modules`).
