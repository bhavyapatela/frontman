# FRONTMAN — Verification Backlog

## Sandbox Execution Constraints
In this agent execution environment:
- **Executable:** `.venv\Scripts\ruff.exe` (lint + format check) and `git`.
- **Unavailable in sandbox:** `.venv\Scripts\python.exe`, `pytest`, `mypy`, `alembic`, `pip`, and the Docker Engine named pipe (`frontman-postgres` container).

Per the Honest Sandbox Execution & Verification Policy, no deliverable or commit may be promoted to `RUNTIME_VERIFIED` or `INTEGRATION_VERIFIED` without captured passing execution output. All runtime checks below remain queued for host/CI execution.

## Pending Runtime Verification Items

| ID | Category | Command / Check | Target Scope | Current Status |
| :--- | :--- | :--- | :--- | :--- |
| `VB-001` | Static Typecheck | `.venv\Scripts\mypy.exe src/` | Full `src/` package (`strict = true`) | `STATIC_VERIFIED` (syntax/lint only; mypy not executable in sandbox) |
| `VB-002` | Dependency Install | `.venv\Scripts\pip.exe install -e .[dev]` & `langgraph>=0.2.0` | Project dependencies | Pending Wave 2 (`pyproject.toml` update) & host venv sync |
| `VB-003` | Database Migrations | `.venv\Scripts\alembic.exe upgrade head` & `downgrade base` | `alembic/versions/0001_initial_schema.py` (and upcoming `0002`) against isolated `TEST_DATABASE_URL` | Pending host PostgreSQL 16 (`frontman-postgres`) |
| `VB-004` | Core & DB Unit/Isolation Tests | `.venv\Scripts\pytest.exe -v tests/test_config.py tests/test_db.py tests/test_db_isolation.py` | Config validation, `TEST_DATABASE_URL` fail-closed isolation, schema round-trip | Pending host Python + isolated `TEST_DATABASE_URL` |
| `VB-005` | LLM & Budget Tests | `.venv\Scripts\pytest.exe -v tests/test_llm.py tests/test_token_budget.py` | `GroqAdapter` normalization/retry, `BudgetedLLMClient` reservation/reconciliation | Pending host Python |
| `VB-006` | Agent Contract & Execution Tests | `.venv\Scripts\pytest.exe -v tests/test_agent_contracts.py tests/test_agents.py` | Agent contracts, `Planner`, `Architect`, `Implementer`, `Verifier` | Pending host Python |
| `VB-007` | Workspace & Safety Tests | `.venv\Scripts\pytest.exe -v tests/test_workspace_manager.py tests/test_safety_runner.py tests/test_worktree.py` | Path traversal/secret blocks, `SafetyPolicy`, `CommandRunner`, `GitWorktreeManager` | Pending host Python |
| `VB-008` | Verification & Orchestrator Tests | `.venv\Scripts\pytest.exe -v tests/test_verification_runner.py tests/test_orchestrator.py tests/test_workflow_e2e.py` | `VerificationRunner`, `IntegrationCoordinator`, `RecoveryManager`, `FrontmanWorkflow` | Pending host Python |
| `VB-009` | CLI Tests | `.venv\Scripts\pytest.exe -v tests/test_cli.py` | Typer CLI (`--help`, `doctor`, `init`, `approve`) | Pending host Python |
| `VB-010` | Full Baseline Suite | `.venv\Scripts\pytest.exe -v` | Entire `tests/` suite with isolated `TEST_DATABASE_URL` | Pending host Python + Docker PostgreSQL |
