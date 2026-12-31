# FRONTMAN — Verification Backlog

## Documentation and current evidence update

The documentation now distinguishes implemented API/dashboard behavior from remaining capability gaps. The setup instructions, CLI commands, local HTTP routes, loopback security boundary, usage-window limitations, and database-test isolation requirements are documented in the root README and linked references.

Latest captured Python evidence from the 2026-12-31 work session:

| Check | Result |
| :--- | :--- |
| `ruff check src tests` | Passed |
| `ruff format --check src tests` | Passed: 83 files formatted |
| API module bytecode compilation | Passed |
| Focused CLI/API contract tests | 20 passed, 1 skipped because FastAPI is unavailable |
| Persisted usage query test | 1 passed |
| API route runtime | Unverified; optional web dependencies could not be installed because package-index DNS failed |
| Frontend typecheck/build | Unverified; npm dependencies were unavailable |
| PostgreSQL migrations/integration | Unverified; no isolated `TEST_DATABASE_URL` was available |
| mypy | Not run |

The earlier broader focused run recorded below remains relevant: 32 passed, 2 skipped, with the scheduler high-risk escalation regression failing. Do not interpret successful static or focused checks as a passing full suite.

## 2026-12-31 Sprint Execution Update

The configured `.venv` Python launchers remain unusable, but the PostgreSQL 18 pgAdmin Python 3.13 interpreter successfully ran project tests after adding the existing `.venv\Lib\site-packages`, `src`, and repository paths to `sys.path`. No environment was replaced.

| Check | Result |
| :--- | :--- |
| `ruff check src tests` | Passed after formatting test import blocks |
| `ruff format --check src tests` | Passed: 80 files already formatted |
| Focused CLI, factory, workspace, worktree, and scheduler claiming tests | Passed: 32 passed, 2 skipped |
| `tests/test_scheduler.py::test_scheduler_escalates_security_findings_and_approval_required` | Failed: expected `GATE_HIGH_RISK` outcome was not returned despite a security finding; investigate scheduler escalation propagation |
| PostgreSQL integration tests | Not run: no isolated `TEST_DATABASE_URL` is configured |
| mypy and Alembic migration checks | Not run |

The focused tests were run with `--basetemp=.pytest-work`; generated temporary worktrees were removed after execution. Do not treat the failing scheduler regression or unavailable database checks as verified.

## Control Center API Check

The optional API source and CLI entry point pass Ruff and Python bytecode compilation. The API contract test uses `pytest.importorskip("fastapi")` and skipped in this environment. Installing `fastapi` and `uvicorn[standard]` into the existing site-packages target failed because `pypi.org` could not be resolved. Retry `python -m pip install -e ".[web]"` when package-index access is available, then run `pytest -v tests/test_api_contract.py` and exercise `frontman serve` against a disposable PostgreSQL database.

## Control Center Frontend Check

The Next.js App Router source and package manifest are present under `frontend/`. `npm install`, `npm run typecheck`, and `npm run build` were not run: the environment cannot resolve package registries, and the npm cache contains no Next.js or React packages. Run these checks after package access is restored. No generated `node_modules` or `.next` output was added.

An `npm install --ignore-scripts --no-audit --no-fund` attempt produced no output for about 40 seconds and was interrupted. The package and TypeScript configuration files do parse as JSON, but no TypeScript compiler or frontend runtime check was available. The Control Center source must be typechecked and built after dependencies can be installed.

## Sandbox Execution Constraints
In this agent execution environment:
- **Executable:** `.venv\Scripts\ruff.exe` (lint + format check) and `git`.
- **Unavailable in sandbox:** `.venv\Scripts\python.exe`, `pytest`, `mypy`, `alembic`, `pip`, and the Docker Engine named pipe (`frontman-postgres` container).

Per the Honest Sandbox Execution & Verification Policy, no deliverable or commit may be promoted to `RUNTIME_VERIFIED` or `INTEGRATION_VERIFIED` without captured passing execution output. All runtime checks below remain queued for host/CI execution.

## Previous Local Runtime Attempt

The following checks were run in the current Windows workspace:

| Command | Result |
| :--- | :--- |
| `git rev-list --count HEAD` | `192` commits at the previous runtime attempt |
| `ruff check .` | Passed: `All checks passed!` |
| `ruff format --check .` | Passed: `90 files already formatted` |
| `.venv\Scripts\python.exe --version` | Blocked: launcher cannot access its configured interpreter |
| `.venv\Scripts\pytest.exe --version` | Blocked: launcher cannot access the same configured interpreter |
| `.venv\Scripts\mypy.exe --version` | Blocked: launcher cannot access the same configured interpreter |
| `.venv\Scripts\frontman.exe --help` | Blocked: launcher cannot access the same configured interpreter |
| `.venv\Scripts\alembic.exe current` | Blocked: launcher cannot access the same configured interpreter |
| `docker ps` | Blocked: Docker Desktop engine pipe is unavailable |

`.venv\pyvenv.cfg` identifies a Python 3.13.14 interpreter under the WindowsApps Python alias directory. The alias executable is zero bytes and cannot start. No `py` launcher or alternate Python installation was found in the standard per-user or Program Files locations checked. The existing `.venv` has not been deleted or replaced. PostgreSQL connectivity, migrations, pytest, mypy, CLI runtime, and end-to-end workflows remain unverified. Restore a usable Python installation and a disposable PostgreSQL service before retrying those checks.

## Current Sprint Static Check

After the CLI doctor fix and README update, `ruff check .` passed with `All checks passed!`, `ruff format --check .` passed with `90 files already formatted`, and `git diff --check` reported no whitespace errors. Pytest remains blocked because the configured `.venv` interpreter cannot start.

## Pending Runtime Verification Items

| ID | Category | Command / Check | Target Scope | Current Status |
| :--- | :--- | :--- | :--- | :--- |
| `VB-001` | Static Typecheck | `.venv\Scripts\mypy.exe src/` | Full `src/` package (`strict = true`), including Wave 1 (`core/`, `db/`, `llm/`, `workspace/`, `security/`), Wave 2 (`agents/`, `orchestrator/`), and Wave 3a (`verification/`, `orchestrator/` scheduler/recovery/factory) additions (`langgraph` override configured in `pyproject.toml`) | `STATIC_VERIFIED` (syntax/lint/cross-module import review only; mypy not executable in sandbox) |
| `VB-002` | Dependency Install | `.venv\Scripts\pip.exe install langgraph>=0.2.0` & `.venv\Scripts\pip.exe install -e .[dev]` | `pyproject.toml` dependencies (`langgraph>=0.2.0` added in Wave 2) and host venv sync | Pending host venv sync (`langgraph>=0.2.0` install required for LangGraph backend execution) |
| `VB-003` | Database Migrations | `.venv\Scripts\alembic.exe upgrade head` & `downgrade base` | `alembic/versions/0001_initial_schema.py` and `alembic/versions/0002_extended_factory_schema.py` (reverse-FK `downgrade`) against isolated `TEST_DATABASE_URL` | Pending host PostgreSQL 16 (`frontman-postgres`) |
| `VB-004` | Core & DB Unit/Isolation Tests | `.venv\Scripts\pytest.exe -v tests/test_config.py tests/test_logging_errors.py tests/test_db.py tests/test_db_isolation.py tests/test_db_extended.py` | Extended `Settings`, `FrontmanError`, secret-redacting JSON logging, `TEST_DATABASE_URL` isolation, `0002` schema & extended repositories | Pending host Python + isolated `TEST_DATABASE_URL` |
| `VB-005` | LLM & Resilience/Budget Tests | `.venv\Scripts\pytest.exe -v tests/test_llm.py tests/test_token_budget.py tests/test_llm_resilience.py` | `GroqAdapter` fenced JSON + breaker, `CostEstimator`, `CircuitBreaker`, `complete_with_repair`, `DeterministicMockProvider`, `SQLTokenBudgetStore` | Pending host Python |
| `VB-006` | Agent Contract & Execution Tests | `.venv\Scripts\pytest.exe -v tests/test_agent_contracts.py tests/test_agents.py tests/test_agent_extended.py` | Agent contracts (`FileEdit`, `TaskDraft`, `DeliveryReport`), `ContextManager`, `BaseAgent`, `Planner`, `Architect`, `TaskPlanner` (DAG validation), `Implementer` (edits & commits), `Verifier`, `SecurityReviewer`, `DeliveryCoordinator` | Pending host Python |
| `VB-007` | Workspace, Isolation & Security Audit Tests | `.venv\Scripts\pytest.exe -v tests/test_workspace_manager.py tests/test_safety_runner.py tests/test_worktree.py tests/test_security_audit.py` | Symlink/secret/binary/size guards, `SafetyPolicy` + `scan_prompt_injection`, `CommandRunner` Popen cleanup, `DockerIsolationRunner`, `GitWorktreeManager`, `SecurityAuditService` | Pending host Python |
| `VB-008` | Artifacts, Approvals & LangGraph Workflow Tests | `.venv\Scripts\pytest.exe -v tests/test_artifacts.py tests/test_approvals.py tests/test_workflow_langgraph.py tests/test_workflow_e2e.py` | `ArtifactService` SHA-256/versioning/lifecycle, `ApprovalManager` gates & audit logs, `FrontmanStateGraph` LangGraph/fallback parity, checkpoint persistence, `GATE_HIGH_RISK` resume, bounded loops, and E2E workflow | Pending host Python + `pip install langgraph>=0.2.0` |
| `VB-009` | Verification, Scheduler, Integration & Recovery Tests | `.venv\Scripts\pytest.exe -v tests/test_verification_runner.py tests/test_orchestrator.py tests/test_scheduler.py tests/test_recovery.py` | Expanded `VerificationRunner` (ruff format, evidence payload/checksum, Docker hook, persistence), `claiming` transitions/retry/propagation, serialized `IntegrationCoordinator` (locks, security rollback, delivery gate), `TaskScheduler`, and `RecoveryManager` (`RecoveryPlan`, tampered checkpoint fail-closed) | Pending host Python |
| `VB-010` | CLI Tests | `.venv\Scripts\pytest.exe -v tests/test_cli.py` | Typer CLI help/version, all 14 command registrations, rejection validation, and UUID validation | Pending host Python |
| `VB-011` | FactoryOrchestrator E2E & PostgreSQL Integration Tests | `.venv\Scripts\pytest.exe -v tests/test_factory_e2e.py` | Full idea-to-delivery `FactoryOrchestrator` flow (`DeterministicMockProvider`), gate rejection rework, `GATE_HIGH_RISK` pause/resume, crash recovery, and isolated `TEST_DATABASE_URL` integration checks | Pending host Python + isolated `TEST_DATABASE_URL` |
| `VB-012` | Full Wave 3a Integrated Suite | `.venv\Scripts\pytest.exe -v` | Entire `tests/` suite (25 test modules) with isolated `TEST_DATABASE_URL` and `langgraph>=0.2.0` installed | Pending host Python + Docker PostgreSQL |
