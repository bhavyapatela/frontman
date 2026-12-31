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

## Verification state

The repository currently records static verification. Runtime tests, strict type checking, and PostgreSQL migration/integration execution must be reported separately with their actual results. See [VERIFICATION_BACKLOG.md](VERIFICATION_BACKLOG.md).
