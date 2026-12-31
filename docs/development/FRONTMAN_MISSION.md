# FRONTMAN — Persistent Mission Roadmap & Verification Tracker

## Overall Objective
Build **FRONTMAN**, a local-first, CLI-first autonomous AI software engineering factory progressing end-to-end from:
`Idea -> Requirements -> Spec -> Architecture -> Task Plan -> Isolated Implementation -> Independent Verification -> Security Review -> Serialized Integration -> Final Delivery`
with `>= 220` genuine local conventional commits on `main`.

## Architecture Decisions (Frozen)
- **Language / CLI:** Python 3.11+, Typer, Pydantic v2, pydantic-settings
- **Database:** PostgreSQL 16, SQLAlchemy 2.0, Alembic, psycopg 3 (never SQLite; strict `TEST_DATABASE_URL` isolation)
- **Orchestration:** LangGraph behind thin internal facade (`FrontmanStateGraph`) with external `WorkflowCheckpoint` persistence
- **LLM:** `LLMProvider` protocol + `GroqAdapter` (`GROQ_API_KEY`) + `DeterministicMockProvider` for offline/unit runs
- **Isolation:** `WorkspaceManager` + `SafetyPolicy` + `CommandRunner` + Git worktrees (`frontman/task-<id>`) + `frontman/integration` + protected `main` + optional `DockerIsolationRunner`

## 5-State Verification Taxonomy
Every deliverable, phase, and commit uses this exact taxonomy:

| State | Meaning | Promotion Criteria |
| :--- | :--- | :--- |
| `IMPLEMENTED` | Code and associated tests are written | Implementation + unit/integration test files exist in repository |
| `STATIC_VERIFIED` | Static checks and inspection passed | `.venv\Scripts\ruff.exe check .` and `.venv\Scripts\ruff.exe format --check .` exit `0`, plus AST/syntax/import/type-annotation review |
| `RUNTIME_VERIFIED` | Runtime tests actually executed & passed | Executed `pytest`, `mypy`, `alembic upgrade head`, or CLI runs with captured passing output (never claimed without execution) |
| `INTEGRATION_VERIFIED` | Integrated workflow passed independent checks | Requires prior `RUNTIME_VERIFIED` execution evidence: merged on `frontman/integration` / `main` with executed independent verification passing |
| `BLOCKED` | Genuine dependency or failure blocks progress | Explicit blocker documented with root cause |

## Phase Status (Wave 0 & Phases A–M)

- [x] **Wave 0 — Baseline Cleanup & Ledger Bootstrap** (`STATIC_VERIFIED`): Resolved all 15 baseline Ruff errors (`F821`, invalid walrus syntax, `I001`, 12 `E501` violations), formatted all 56 Python files, and bootstrapped mission/backlog/ledger artifacts.
- [~] **Phase A — Foundation, Configuration, Logging, Errors & PostgreSQL Persistence** (`STATIC_VERIFIED` — pending runtime execution): Core `FrontmanError` hierarchy, secret-redacting structured JSON/text logging, extended `Settings`, `DatabaseSessionManager`/`get_db_identity`, 5 extended DB models (`WorkflowRun`, `WorkflowCheckpoint`, `SecurityAuditLog`, `DeliveryReport`, `TokenBudgetReservation`), extended repositories, and Alembic migration `0002_extended_factory_schema`.
- [~] **Phase B — LLM Infrastructure** (`STATIC_VERIFIED` — pending runtime execution): `CostEstimator` Decimal pricing, `CircuitBreaker` state machine, `structured.complete_with_repair`, `DeterministicMockProvider`, `SQLTokenBudgetStore` with row-locked reservations, `BudgetedLLMClient` usage/cost/breaker integration, and `GroqAdapter` single-pass fenced JSON + circuit-breaker integration.
- [~] **Phase C — Agent System** (`STATIC_VERIFIED` — pending runtime execution): `ContextManager` secret-blocking & bounded prompt snippets, `BaseAgent` structured repair & `BudgetedLLMClient` scoping, extended `FileEdit`/`TaskDraft`/`DeliveryReport` contracts, `PlannerAgent` (`NEEDS_INPUT` + `spec_summary`), `ArchitectAgent`, `TaskPlannerAgent` with Kahn DAG cycle detection, workspace-aware `ImplementerAgent` (`FileEdit` + worktree commit), enriched `VerifierAgent`, expanded `SecurityReviewerAgent`, and `DeliveryCoordinatorAgent`.
- [~] **Phase D — Workspace & Execution Isolation** (`STATIC_VERIFIED` — pending runtime execution): `WorkspaceManager` per-segment symlink/nested-secret/binary/size hardening, `SafetyPolicy` metacharacter/shell/network/destructive-git hardening + `scan_prompt_injection`, `CommandRunner` `Popen` process-tree timeout cleanup & bounded output truncation, `GitWorktreeManager` list/commit/cleanup helpers, and `DockerIsolationRunner`.
- [~] **Phase E — LangGraph Orchestration Facade & State** (`STATIC_VERIFIED` — pending runtime execution): `langgraph>=0.2.0` dependency and mypy override in `pyproject.toml`, `FrontmanStateGraph` facade with shared `TRANSITION_TABLE` and local fallback parity, extended `WorkflowState` with SHA-256 checkpoint payload helpers, and external `WorkflowRun`/`WorkflowCheckpoint` persistence in `FrontmanWorkflow`.
- [~] **Phase F — Versioned Artifacts & Integrity** (`STATIC_VERIFIED` — pending runtime execution): `ArtifactService` with canonical `sha256:<hex>` checksums, `verify_integrity` tamper detection, monotonic versioning per project/type, `ARTIFACT_LIFECYCLE_ORDER` validation, approval tracking, and `ArtifactRepository` persistence.
- [~] **Phase G — Human Approval Gates & Routing** (`STATIC_VERIFIED` — pending runtime execution): `GateType` (`spec_arch`, `task_plan`, `high_risk`, `final_delivery`), `ApprovalManager` idempotent `ensure_pending_gate`, `require_approved_gate`, `ExecutionLog`/`SecurityAuditService` emission, non-looping `GATE_HIGH_RISK` resume, and bounded rejection iteration loops.
- [~] **Phase H — Parallel Task Claiming & Scheduler** (`STATIC_VERIFIED` — pending runtime execution): Validated `claiming` transitions/release/completion/retry-aware `fail_task` and transitive `propagate_blocked_dependents`, `TaskScheduler` semaphore concurrency pool with worktree isolation, `GATE_HIGH_RISK` security escalation, `DEPENDENCY_DEADLOCK` detection, and serialized `IntegrationCoordinator` with post-merge `SecurityReviewerAgent` scan/rollback and `ApprovalManager` `final_delivery` gate enforcement.
- [~] **Phase I — Independent Verification & Crash Recovery** (`STATIC_VERIFIED` — pending runtime execution): `VerificationRunner` with `ruff format --check`, structured `evidence_payload` + SHA-256 checksum, optional `DockerIsolationRunner` hook, and `persist_evidence`; `RecoveryManager.evaluate_stale_task` (`integrating`/`verified`/merge-abort handling) and fail-closed `recover_project` (`RecoveryPlan`, checkpoint checksum verification, DB task reconciliation).
- [~] **Phase J — Security Audit Service & Policy Escalation** (`STATIC_VERIFIED` — pending runtime execution): `SecurityAuditService` persisting `SecurityAuditLog` via `SecurityAuditLogRepository` and evaluating `GATE_HIGH_RISK` / `BLOCKED` escalation.
- [~] **Phase K — End-to-End Factory Coordinator** (`STATIC_VERIFIED` — pending runtime execution): `FactoryOrchestrator` (`create_project`, `list_projects`, `inspect_project`, `submit_idea`, `run_project`, `list_approvals`, `resolve_approval`, `list_tasks`, `list_artifacts`, `list_logs`, `recover_project`, `deliver_project`, and `for_testing`) uniting persistence, agents, safety, scheduler, recovery, and Git delivery.
- [~] **Phase L — Complete Typer CLI & Rendering** (`RUNTIME_VERIFIED` for CLI tests; full workflow pending): Implemented the planned 14 commands (`init`, `list`, `inspect`, `submit`, `run`, `approve`, `reject`, `tasks`, `artifacts`, `status`, `logs`, `recover`, `config`, `doctor`). The `status` output now presents a concise project/workflow summary, with tests for rendering, service wiring, validation, and secret-safe config output. CLI tests passed in the repaired execution path.
- [~] **Phase M — Documentation & Deterministic Example Mission** (`IMPLEMENTED`; runtime walkthrough pending): Updated `README.md`, added `docs/development/{ARCHITECTURE,CLI_REFERENCE,DEVELOPER_GUIDE}.md`, and added `examples/todo_api_mission/{README.md,mission.yaml}`. The example is a deterministic-provider walkthrough specification; it has not been executed end to end.

## Verification Backlog Summary
The configured `.venv` Python launcher remains broken, but the installed PostgreSQL/pgAdmin Python 3.13 interpreter can run tests when the existing `.venv\Lib\site-packages` and project paths are injected. On 2026-12-31, Ruff check and format check passed for `src` and `tests`, and a focused suite passed (32 passed, 2 skipped). A scheduler security escalation regression still fails, and PostgreSQL integration tests were not run because no isolated `TEST_DATABASE_URL` is configured. Mypy and migrations remain unverified. See `docs/development/VERIFICATION_BACKLOG.md` for the detailed sprint evidence.
