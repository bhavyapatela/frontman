# FRONTMAN Developer Guide

This guide covers local setup, database safety, static/runtime checks on Windows and cross-platform environments, and the boundaries of the optional browser Control Center.

## Prerequisites and setup

- Python 3.11 or newer.
- PostgreSQL 16 for persisted workflows and integration checks.
- Git for worktree-based task execution.
- Docker when using the repository's PostgreSQL Compose service or Docker task isolation.
- Node.js 20.9 or newer only when running the optional Next.js frontend.

From the repository root, create a virtual environment and install development dependencies:

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
Copy-Item .env.example .env
```

Set `DATABASE_URL` in `.env` for your local PostgreSQL instance. The example file uses development-only Compose credentials. Set `GROQ_API_KEY` when using the live provider; for deterministic offline development, set `USE_MOCK_LLM=true`. Mock mode still uses the database.

Start the repository's local PostgreSQL service when Docker is available:

```powershell
docker compose up -d
alembic upgrade head
frontman doctor
```

`frontman doctor` checks configuration and database connectivity (defaulting to `--format text`; pass `--format json` for structured `DoctorReport` output). It does not verify provider credentials by making a live provider request.

## Static checks and mypy configuration

`pyproject.toml` configures Ruff (`line-length = 100`, `target-version = "py311"`, lint rules `E`, `F`, `I`, `UP`, `B`), strict `mypy` (`strict = true`, `mypy_path = "src"`), and `pytest` (`asyncio_default_fixture_loop_scope = "function"`, `testpaths = ["tests"]`).

`pyproject.toml` includes `[[tool.mypy.overrides]]` for optional/third-party packages (`langgraph`, `fastapi`, `starlette`, `uvicorn` with `ignore_missing_imports = true`, and `frontman.api.*` with `disallow_untyped_decorators = false`) so strict type checking passes cleanly (`0` errors) even when `[web]` extras are not installed:

```powershell
ruff check .
ruff format --check .
mypy src/
pytest -v
```

## Windows local Python, `pgAdmin` fallback, and `MAX_PATH` guidance

On Windows machines where `.venv\Scripts\python.exe` points to a zero-byte WindowsApps alias, `ruff.exe` still runs directly, while Python modules (`mypy`, `pytest`) can be invoked via an installed Python runtime such as PostgreSQL 18's `pgAdmin` Python with `.venv\Lib\site-packages` and `src` injected on `sys.path`:

```powershell
.venv\Scripts\ruff.exe check .
.venv\Scripts\ruff.exe format --check .

& "C:\Program Files\PostgreSQL\18\pgAdmin 4\python\python.exe" -c "import site, sys; site.addsitedir(r'c:\Users\Bhavya Patela\frontman\.venv\Lib\site-packages'); sys.path.insert(0, r'c:\Users\Bhavya Patela\frontman\src'); from mypy import main as mypy_main; mypy_main.main(args=['src/'])"

& "C:\Program Files\PostgreSQL\18\pgAdmin 4\python\python.exe" -c "import site, sys; site.addsitedir(r'c:\Users\Bhavya Patela\frontman\.venv\Lib\site-packages'); sys.path.insert(0, r'c:\Users\Bhavya Patela\frontman\src'); import pytest; sys.exit(pytest.main(['-v', '--basetemp=.pytest-work']))"
```

When running tests that create temporary Git repositories and `.worktrees\task-<uuid>` directories on Windows, pass `--basetemp=.pytest-work` to `pytest` to keep temporary directory paths short and avoid Windows `MAX_PATH` failures. Remove `.pytest-work` after the run so `git status` stays clean.

## Database isolation and optional web/frontend checks

Database integration and migration tests must use a dedicated disposable database selected through `TEST_DATABASE_URL`. Confirm its host and database name before running tests, especially tests that create or downgrade schemas. Never point migration tests at a development or production database. If PostgreSQL or Docker is unavailable, record the relevant checks as unverified or `BLOCKED` instead of treating static checks as runtime evidence.

For the optional API, install `python -m pip install -e ".[web]"` and run `frontman serve --port 8000`. The API binds to `127.0.0.1`, has no authentication, and allows browser CORS only from the configured local frontend origins (`http://localhost:3000`, `http://127.0.0.1:3000`). CORS does not provide access control. See [API_REFERENCE.md](API_REFERENCE.md).

For the optional browser app:

```powershell
cd frontend
npm install
npm run typecheck
npm run build
npm run dev
```

The app expects the API at `http://127.0.0.1:8000` and runs at `http://localhost:3000`. It polls persisted backend records (including batched overview totals, checkpoint history, verification evidence, artifact content, and task worktree diffs). It does not provide live agent presence, SSE/WebSocket push events, stage durations, or an unbounded historical cost timeline. See [../../frontend/README.md](../../frontend/README.md).

## Configuration

Settings are loaded from environment variables and `.env`. Important settings include `DATABASE_URL`, `GROQ_API_KEY`, `GROQ_DEFAULT_MODEL`, `MAX_CONCURRENCY`, `DEFAULT_TOKEN_BUDGET`, `USE_MOCK_LLM`, `DOCKER_ISOLATION_ENABLED`, and `MAX_WORKFLOW_ITERATIONS`. The CLI `config` command intentionally omits secret values and scrubs credentials via `frontman.cli.rendering`.

## Workflow, execution, and recovery

The factory persists workflow state and checksummed checkpoints. A workflow can pause at `spec_arch`, `task_plan`, `high_risk`, and `final_delivery` approval gates. Resolve a gate through the CLI (`frontman approve` / `frontman reject`), resume with `frontman run PROJECT_ID`, inspect checkpoints/evidence/diffs (`frontman history`, `frontman verification`, `frontman task-diff`), and finalize with `frontman deliver PROJECT_ID`. Final delivery requires an approved `final_delivery` gate.

Tasks execute in repo-locked, crash-safe Git worktrees and pass through verification and security review before integration. Integration is serialized onto `frontman/integration`. Recovery reconciles saved workflow and task state (including `blocked` / `GATE_HIGH_RISK` tasks) and fails closed on checkpoint checksum mismatches; investigate integrity errors rather than bypassing them.

## Security practices

- Use a least-privilege PostgreSQL role and keep credentials out of logs and command output.
- Keep the unauthenticated API on loopback; do not expose it to a network.
- Review approval-gate artifacts and feedback before approving work.
- Keep command execution, PowerShell/UNC path restrictions, and Docker isolation settings explicit.
- Keep backups of the target repository and database according to local operational practice.

For component boundaries, see [ARCHITECTURE.md](ARCHITECTURE.md). For command syntax, see [CLI_REFERENCE.md](CLI_REFERENCE.md). For the current verification evidence and gaps, see [VERIFICATION_BACKLOG.md](VERIFICATION_BACKLOG.md).
