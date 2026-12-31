# FRONTMAN Developer Guide

This guide covers local setup, database safety, checks, and the boundaries of the optional browser Control Center.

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
```

Apply migrations and check the selected database:

```powershell
alembic upgrade head
frontman doctor
```

`frontman doctor` checks configuration and database connectivity. It does not verify provider credentials by making a provider request.

## Checks and database isolation

Run the Python checks from the repository root:

```powershell
ruff check src tests
ruff format --check src tests
mypy src/
pytest -v
```

Database integration and migration tests must use a dedicated disposable database selected through `TEST_DATABASE_URL`. Confirm its host and database name before running tests, especially tests that create or downgrade schemas. Never point migration tests at a development or production database. If PostgreSQL or Docker is unavailable, record the relevant checks as unverified instead of treating static checks as runtime evidence.

For the optional API, install `python -m pip install -e ".[web]"` and run `frontman serve --port 8000`. The API binds to `127.0.0.1`, has no authentication, and allows browser CORS only from the configured local frontend origins. CORS does not provide access control. See [API_REFERENCE.md](API_REFERENCE.md).

For the optional browser app:

```powershell
cd frontend
npm install
npm run typecheck
npm run build
npm run dev
```

The app expects the API at `http://127.0.0.1:8000` and runs at `http://localhost:3000`. It polls persisted backend records. It does not provide live agent presence, push events, worktree diffs, or artifact-content download. Token usage is shown from the bounded latest-record API window; estimated cost is not a historical cost timeline. See [../frontend/README.md](../frontend/README.md).

## Configuration

Settings are loaded from environment variables and `.env`. Important settings include `DATABASE_URL`, `GROQ_API_KEY`, `GROQ_DEFAULT_MODEL`, `MAX_CONCURRENCY`, `DEFAULT_TOKEN_BUDGET`, `USE_MOCK_LLM`, `DOCKER_ISOLATION_ENABLED`, and `MAX_WORKFLOW_ITERATIONS`. The CLI `config` command intentionally omits secret values.

## Workflow, execution, and recovery

The factory persists workflow state and checksummed checkpoints. A workflow can pause at specification, task-plan, high-risk, and final-delivery approval gates. Resolve a gate through the CLI, then resume with `frontman run PROJECT_ID`. Final delivery requires an approved final-delivery gate.

Tasks execute in Git worktrees and pass through verification and security review before integration. Integration is serialized. Recovery reconciles saved workflow and task state; investigate integrity errors rather than bypassing them. Worktree and rollback behavior depend on the state of the target repository, so use a repository whose Git state and access you understand.

## Security practices

- Use a least-privilege PostgreSQL role and keep credentials out of logs and command output.
- Keep the unauthenticated API on loopback; do not expose it to a network.
- Review approval-gate artifacts and feedback before approving work.
- Keep command execution and Docker isolation settings explicit.
- Keep backups of the target repository and database according to local operational practice.

For component boundaries, see [ARCHITECTURE.md](ARCHITECTURE.md). For command syntax, see [CLI_REFERENCE.md](CLI_REFERENCE.md). For the current verification evidence and gaps, see [VERIFICATION_BACKLOG.md](VERIFICATION_BACKLOG.md).
