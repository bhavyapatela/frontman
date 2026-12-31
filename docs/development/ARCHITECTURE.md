# FRONTMAN Architecture

FRONTMAN is a local-first project workflow coordinator. Its Python package is split into agents, orchestration, persistence, LLM support, workspace controls, verification, and a Typer CLI.

## Main flow

`FactoryOrchestrator` coordinates project records and workflow execution. `FrontmanWorkflow` advances the lifecycle through planning and approval stages. The lifecycle state and checkpoints are persisted so the workflow can resume after interruption.

The factory flow is:

1. A user registers a repository and submits an idea.
2. Planner, architect, and task planner agents produce versioned artifacts and a dependency graph.
3. Approval gates pause the workflow for human review.
4. `TaskScheduler` claims ready tasks and runs implementation in isolated Git worktrees.
5. A verifier checks each task; security review can block work or request a high-risk approval.
6. `IntegrationCoordinator` serializes integration, checks the merged result, and can roll back a failing merge.
7. A final delivery approval is required before merging the integration branch to `main`.

## Agents

- `PlannerAgent` turns an idea into requirements and a product specification.
- `ArchitectAgent` creates architecture artifacts.
- `TaskPlannerAgent` creates a dependency-aware task plan and rejects invalid cycles.
- `ImplementerAgent` applies file edits in a task worktree.
- `VerifierAgent` evaluates task acceptance criteria and records evidence.
- `SecurityReviewerAgent` scans changes and records findings.
- `DeliveryCoordinatorAgent` prepares the final delivery report.
- `BaseAgent` provides shared context, provider invocation, repair, and execution metadata.

## Persistence

SQLAlchemy models and repositories use PostgreSQL. Alembic migrations define the schema. Projects, tasks, artifacts, approval gates, workflow runs, checksummed checkpoints, execution logs, security audit records, token usage, and delivery reports are persisted. Database test setup is required to use `TEST_DATABASE_URL`; do not point migration or integration tests at a development database.

Artifacts are versioned by project and type and carry canonical SHA-256 checksums. Workflow checkpoint checksums are validated during recovery. The `RecoveryManager` reconciles persisted task and workflow state and fails closed when checkpoint integrity cannot be established.

## Isolation and security

`WorkspaceManager` constrains file access to the project workspace and rejects unsafe paths and file types. `SafetyPolicy` classifies shell commands before `CommandRunner` executes them. Git worktrees isolate task changes. Optional `DockerIsolationRunner` provides a container execution hook when enabled. The integration coordinator serializes merges and runs post-merge security review.

These controls reduce risk but do not replace OS permissions, database access controls, or human review of approval gates.

## Local Control Center

The optional HTTP adapter in `frontman.api.app` calls the same `FactoryOrchestrator` used by the CLI and serializes existing Pydantic summaries and persisted log records. It does not introduce a second workflow engine or store. `frontman serve` binds the service to `127.0.0.1`; the API has no user authentication or role model.

The separate Next.js frontend reads and mutates state through that API. It polls persisted project, task, approval, log, artifact, and usage records. Token charts are based on the bounded latest-record usage response. Agent presence, push events, worktree diffs, artifact contents, stage durations, and complete historical cost series are not currently exposed capabilities.

```mermaid
flowchart LR
    CLI[Typer CLI] --> Factory[FactoryOrchestrator]
    Browser[Next.js Control Center] --> API[Local HTTP adapter]
    API --> Factory
    Factory --> Workflow[Workflow and agents]
    Factory --> Repos[Repositories]
    Repos --> DB[(PostgreSQL)]
    Workflow --> Workspace[Git worktrees and verification]
    Workspace --> Repos
```

## Verification state

Verification evidence is mixed and must be reported by check rather than as a single status. Ruff checks and formatting pass, and focused Python tests cover selected CLI, workflow, and usage behavior. The API contract module is skipped when the optional FastAPI dependency is unavailable; API and browser runtime checks remain unverified in that environment. Strict type checking and PostgreSQL migration/integration execution also require separate evidence and an isolated test database. See [VERIFICATION_BACKLOG.md](VERIFICATION_BACKLOG.md).
