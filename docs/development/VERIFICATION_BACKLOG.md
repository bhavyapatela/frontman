# FRONTMAN — Verification Backlog

## Sandbox Execution Constraints
In this agent execution environment:
- **Executable:** `.venv\Scripts\ruff.exe` (lint + format check) and `git`.
- **Unavailable in sandbox:** `.venv\Scripts\python.exe`, `pytest`, `mypy`, `alembic`, `pip`, and the Docker Engine named pipe (`frontman-postgres` container).

Per the Honest Sandbox Execution & Verification Policy, no deliverable or commit may be promoted to `RUNTIME_VERIFIED` or `INTEGRATION_VERIFIED` without captured passing execution output. All runtime checks below remain queued for host/CI execution.

## Pending Runtime Verification Items

| ID | Category | Command / Check | Target Scope | Current Status |
| :--- | :--- | :--- | :--- | :--- |
| `VB-001` | Static Typecheck | `.venv\Scripts\mypy.exe src/` | Full `src/` package (`strict = true`), including Wave 1 (`core/`, `db/`, `llm/`, `workspace/`, `security/`) and Wave 2 (`agents/`, `orchestrator/`) additions (`langgraph` override configured in `pyproject.toml`) | `STATIC_VERIFIED` (syntax/lint/cross-module import review only; mypy not executable in sandbox) |
| `VB-002` | Dependency Install | `.venv\Scripts\pip.exe install langgraph>=0.2.0` & `.venv\Scripts\pip.exe install -e .[dev]` | `pyproject.toml` dependencies (`langgraph>=0.2.0` added in Wave 2) and host venv sync | Pending host venv sync (`langgraph>=0.2.0` install required for LangGraph backend execution) |
| `VB-003` | Database Migrations | `.venv\Scripts\alembic.exe upgrade head` & `downgrade base` | `alembic/versions/0001_initial_schema.py` and `alembic/versions/0002_extended_factory_schema.py` (reverse-FK `downgrade`) against isolated `TEST_DATABASE_URL` | Pending host PostgreSQL 16 (`frontman-postgres`) |
| `VB-004` | Core & DB Unit/Isolation Tests | `.venv\Scripts\pytest.exe -v tests/test_config.py tests/test_logging_errors.py tests/test_db.py tests/test_db_isolation.py tests/test_db_extended.py` | Extended `Settings`, `FrontmanError`, secret-redacting JSON logging, `TEST_DATABASE_URL` isolation, `0002` schema & extended repositories | Pending host Python + isolated `TEST_DATABASE_URL` |
| `VB-005` | LLM & Resilience/Budget Tests | `.venv\Scripts\pytest.exe -v tests/test_llm.py tests/test_token_budget.py tests/test_llm_resilience.py` | `GroqAdapter` fenced JSON + breaker, `CostEstimator`, `CircuitBreaker`, `complete_with_repair`, `DeterministicMockProvider`, `SQLTokenBudgetStore` | Pending host Python |
| `VB-006` | Agent Contract & Execution Tests | `.venv\Scripts\pytest.exe -v tests/test_agent_contracts.py tests/test_agents.py tests/test_agent_extended.py` | Agent contracts (`FileEdit`, `TaskDraft`, `DeliveryReport`), `ContextManager`, `BaseAgent`, `Planner`, `Architect`, `TaskPlanner` (DAG validation), `Implementer` (edits & commits), `Verifier`, `SecurityReviewer`, `DeliveryCoordinator` | Pending host Python |
| `VB-007` | Workspace, Isolation & Security Audit Tests | `.venv\Scripts\pytest.exe -v tests/test_workspace_manager.py tests/test_safety_runner.py tests/test_worktree.py tests/test_security_audit.py` | Symlink/secret/binary/size guards, `SafetyPolicy` + `scan_prompt_injection`, `CommandRunner` Popen cleanup, `DockerIsolationRunner`, `GitWorktreeManager`, `SecurityAuditService` | Pending host Python |
| `VB-008` | Artifacts, Approvals & LangGraph Workflow Tests | `.venv\Scripts\pytest.exe -v tests/test_artifacts.py tests/test_approvals.py tests/test_workflow_langgraph.py tests/test_workflow_e2e.py` | `ArtifactService` SHA-256/versioning/lifecycle, `ApprovalManager` gates & audit logs, `FrontmanStateGraph` LangGraph/fallback parity, checkpoint persistence, `GATE_HIGH_RISK` resume, bounded loops, and E2E workflow | Pending host Python + `pip install langgraph>=0.2.0` |
| `VB-009` | Verification & Orchestrator Tests | `.venv\Scripts\pytest.exe -v tests/test_verification_runner.py tests/test_orchestrator.py` | `VerificationRunner`, `IntegrationCoordinator`, `RecoveryManager` | Pending host Python |
| `VB-010` | CLI Tests | `.venv\Scripts\pytest.exe -v tests/test_cli.py` | Typer CLI (`--help`, `doctor`, `init`, `approve`) | Pending host Python |
| `VB-011` | Full Wave 2 Integrated Suite | `.venv\Scripts\pytest.exe -v` | Entire `tests/` suite (22 test modules) with isolated `TEST_DATABASE_URL` and `langgraph>=0.2.0` installed | Pending host Python + Docker PostgreSQL |
