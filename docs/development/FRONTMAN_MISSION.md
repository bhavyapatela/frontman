# FRONTMAN — Persistent Mission Roadmap & Commit Ledger

## Overall Objective
Build FRONTMAN into a functional, local-first AI software engineering factory progressing from Idea -> Requirements -> Spec -> Architecture -> Task Plan -> Isolated Implementation -> Independent Verification -> Serialized Integration -> Final Delivery, with >= 220 meaningful local conventional commits on `main`.

## Architecture Decisions (Frozen)
- **Language / CLI:** Python 3.11+, Typer, Pydantic v2, pydantic-settings
- **Database:** PostgreSQL 16, SQLAlchemy 2.0, Alembic, psycopg 3
- **Orchestration:** LangGraph behind thin internal facade
- **LLM:** `LLMProvider` protocol + `GroqAdapter` (`GROQ_API_KEY`)
- **Isolation:** `WorkspaceManager` + Git worktrees (`frontman/task-<id>`) + `frontman/integration` + protected `main`

## Phase Status
- [x] **Phase 3.1:** Repository init, `.gitignore`, `.env.example`, `pyproject.toml`, `docker-compose.yml`, `core/config.py`, `cli/app.py`
- [x] **Phase 3.2:** PostgreSQL schema, SQLAlchemy 2.0 models, repositories, Alembic `0001_initial_schema`, `TEST_DATABASE_URL` isolation
- [x] **Phase 3.3:** `LLMProvider` protocol, `GroqAdapter`, normalized errors, retries, usage extraction
- [x] **Phase 3.4:** Typed agent contracts (`Planner`, `Architect`, `Implementer`, `Verifier`)
- [x] **Phase 3.5.1:** Secure `WorkspaceManager`
- [ ] **Phase 3.5.2:** `GitWorktreeManager`, `CommandRunner`, `SafetyPolicy` (Next)
- [ ] **Phase 3.6:** `VerificationRunner` (independent tests, lint, typecheck, evidence)
- [ ] **Phase 3.7:** Token-budget reservation & circuit breaker
- [ ] **Phase 3.8:** Agent implementations (`Planner`, `Architect`, `TaskPlanner`, `Implementer`, `Verifier`)
- [ ] **Phase 3.9:** LangGraph orchestration, `FOR UPDATE SKIP LOCKED` claiming, approval gates, serialized integration, crash recovery
- [ ] **Phase 3.10:** Full CLI product experience (`init`, `list`, `inspect`, `run`, `approve`, `status`, `logs`, `recover`)
- [ ] **Phase 3.11:** End-to-end tests, documentation, examples

## Verification Backlog
- Local `.venv` execution of `pytest`, `ruff`, `mypy`, and `alembic upgrade head` against `frontman-postgres` (agent sandbox lacks host Python/Docker pipe access).

## Latest Commit
- Reconciled via `git rev-list --count HEAD` and `git log --oneline -n 1`.
