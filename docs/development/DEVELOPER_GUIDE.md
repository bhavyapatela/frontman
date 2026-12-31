# FRONTMAN Developer Guide

## Setup

Use Python 3.11 or newer. From the repository root, create and activate a virtual environment, then install the project and development dependencies:

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
```

Start a local PostgreSQL 16 service with the repository compose file when Docker is available:

```powershell
docker compose up -d
```

Copy `.env.example` to `.env` and set `DATABASE_URL` and `GROQ_API_KEY`. For offline development, configure the deterministic mock provider using the supported `USE_MOCK_LLM` setting.

## Database and tests

Apply migrations with `alembic upgrade head`. Before running migration tests or database integration tests, set `TEST_DATABASE_URL` to a dedicated disposable database and verify its host and database name. Never run downgrade tests against a development database.

Run checks from the repository root:

```powershell
ruff check .
ruff format --check .
mypy src/
pytest -v
```

For database tests, keep the test database isolated and available. Record command output and failures; do not mark runtime verification complete based only on static checks.

## Configuration

`Settings` reads `.env` and environment variables. Important settings include `DATABASE_URL`, `GROQ_API_KEY`, `GROQ_DEFAULT_MODEL`, `MAX_CONCURRENCY`, `DEFAULT_TOKEN_BUDGET`, `USE_MOCK_LLM`, `DOCKER_ISOLATION_ENABLED`, and `MAX_WORKFLOW_ITERATIONS`. The CLI `config` command intentionally omits secret values.

## Workflow and approvals

The factory persists workflow state and checksummed checkpoints. A workflow can pause at specification, task-plan, high-risk, and final-delivery gates. Resolve a gate through the CLI, then resume with `frontman run PROJECT_ID`. Final delivery requires an approved final-delivery gate.

## Execution and recovery

Tasks execute in Git worktrees and pass through verification and security review before integration. Integration is serialized. Recovery inspects persisted checkpoints and task states; investigate any integrity error rather than bypassing it. Keep the target repository and database backed up according to local operational practice.

## Security practices

Use a least-privilege PostgreSQL role and keep credentials out of logs and command output. Review approval-gate artifacts before approving them. Keep command execution and Docker isolation configuration explicit. Run the tool against repositories whose access and Git state you understand; worktree and rollback behavior depend on the target repository.

For component boundaries, see [ARCHITECTURE.md](ARCHITECTURE.md). For command syntax, see [CLI_REFERENCE.md](CLI_REFERENCE.md).
