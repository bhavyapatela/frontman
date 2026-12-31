# FRONTMAN

Local-first AI software engineering orchestration system.

## Architecture
- **CLI:** Typer (`frontman --help`, `frontman doctor`, `frontman init`, `frontman approve`)
- **Database:** PostgreSQL 16 + SQLAlchemy 2.0 + Alembic (`alembic upgrade head`)
- **LLM:** `LLMProvider` protocol + `GroqAdapter` (`GROQ_API_KEY`) + `BudgetedLLMClient`
- **Agents:** `PlannerAgent`, `ArchitectAgent`, `TaskPlannerAgent`, `ImplementerAgent`, `VerifierAgent`, `SecurityReviewerAgent`
- **Isolation & Verification:** `WorkspaceManager`, `SafetyPolicy`, `CommandRunner`, `GitWorktreeManager`, `VerificationRunner`
- **Orchestration:** `FrontmanWorkflow`, `FOR UPDATE SKIP LOCKED` task claiming, `ApprovalManager`, `IntegrationCoordinator`, `RecoveryManager`

## Local Setup
```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
docker-compose up -d
alembic upgrade head
frontman doctor
```

## Testing
```powershell
python -m pytest -v
python -m ruff check .
python -m mypy src/
```
