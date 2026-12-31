# FRONTMAN — Verification Backlog

## Sandbox Execution Constraints
In this agent execution environment:
- **Executable:** `.venv\Scripts\ruff.exe` (lint + format check) and `git`.
- **Unavailable in sandbox:** `.venv\Scripts\python.exe`, `pytest`, `mypy`, `alembic`, `pip`, and the Docker Engine named pipe (`frontman-postgres` container).

Per the Honest Sandbox Execution & Verification Policy, no deliverable or commit may be promoted to `RUNTIME_VERIFIED` or `INTEGRATION_VERIFIED` without captured passing execution output. All runtime checks below remain queued for host/CI execution.

## Pending Runtime Verification Items

| ID | Category | Command / Check | Target Scope | Current Status |
| :--- | :--- | :--- | :--- | :--- |
| `VB-001` | Static Typecheck | `.venv\Scripts\mypy.exe src/` | Full `src/` package (`strict = true`), including Wave 1 `core/`, `db/`, `llm/`, `workspace/`, `security/` additions | `STATIC_VERIFIED` (syntax/lint/cross-module import review only; mypy not executable in sandbox) |
| `VB-002` | Dependency Install | `.venv\Scripts\pip.exe install -e .[dev]` & `langgraph>=0.2.0` | Project dependencies | Pending Wave 2 (`pyproject.toml` update) & host venv sync |
| `VB-003` | Database Migrations | `.venv\Scripts\alembic.exe upgrade head` & `downgrade base` | `alembic/versions/0001_initial_schema.py` and `alembic/versions/0002_extended_factory_schema.py` (reverse-FK `downgrade`) against isolated `TEST_DATABASE_URL` | Pending host PostgreSQL 16 (`frontman-postgres`) |
| `VB-004` | Core & DB Unit/Isolation Tests | `.venv\Scripts\pytest.exe -v tests/test_config.py tests/test_logging_errors.py tests/test_db.py tests/test_db_isolation.py tests/test_db_extended.py` | Extended `Settings`, `FrontmanError`, secret-redacting JSON logging, `TEST_DATABASE_URL` isolation, `0002` schema & extended repositories | Pending host Python + isolated `TEST_DATABASE_URL` |
| `VB-005` | LLM & Resilience/Budget Tests | `.venv\Scripts\pytest.exe -v tests/test_llm.py tests/test_token_budget.py tests/test_llm_resilience.py` | `GroqAdapter` fenced JSON + breaker, `CostEstimator`, `CircuitBreaker`, `complete_with_repair`, `DeterministicMockProvider`, `SQLTokenBudgetStore` | Pending host Python |
| `VB-006` | Agent Contract & Execution Tests | `.venv\Scripts\pytest.exe -v tests/test_agent_contracts.py tests/test_agents.py` | Agent contracts, `Planner`, `Architect`, `Implementer`, `Verifier` | Pending host Python |
| `VB-007` | Workspace, Isolation & Security Audit Tests | `.venv\Scripts\pytest.exe -v tests/test_workspace_manager.py tests/test_safety_runner.py tests/test_worktree.py tests/test_security_audit.py` | Symlink/secret/binary/size guards, `SafetyPolicy` + `scan_prompt_injection`, `CommandRunner` Popen cleanup, `DockerIsolationRunner`, `GitWorktreeManager`, `SecurityAuditService` | Pending host Python |
| `VB-008` | Verification & Orchestrator Tests | `.venv\Scripts\pytest.exe -v tests/test_verification_runner.py tests/test_orchestrator.py tests/test_workflow_e2e.py` | `VerificationRunner`, `IntegrationCoordinator`, `RecoveryManager`, `FrontmanWorkflow` | Pending host Python |
| `VB-009` | CLI Tests | `.venv\Scripts\pytest.exe -v tests/test_cli.py` | Typer CLI (`--help`, `doctor`, `init`, `approve`) | Pending host Python |
| `VB-010` | Full Wave 1 Integrated Suite | `.venv\Scripts\pytest.exe -v` | Entire `tests/` suite (18 test modules) with isolated `TEST_DATABASE_URL` | Pending host Python + Docker PostgreSQL |
