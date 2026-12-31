# FRONTMAN

FRONTMAN is a local-first AI software engineering factory. It coordinates planning agents, human approval gates, isolated task worktrees, verification, security review, integration, and recovery for a repository.

## Capabilities

- Plan requirements, architecture, and dependency-aware implementation tasks.
- Run task agents in Git worktrees with workspace and command safety checks.
- Persist workflow state, checksummed artifacts, approvals, logs, and delivery reports in PostgreSQL.
- Pause for human approval, verify task changes, review security findings, and recover interrupted workflows.
- Use Groq or the deterministic mock provider for local workflow development.

## Requirements

- Python 3.11 or newer
- PostgreSQL 16
- Docker Compose for the repository's local PostgreSQL service, or another PostgreSQL 16 instance

## Installation

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
Copy-Item .env.example .env
```

Edit `.env` and set `DATABASE_URL` and `GROQ_API_KEY`. For offline provider calls, set `USE_MOCK_LLM=true`. Start the local database and apply migrations:

```powershell
docker compose up -d
alembic upgrade head
frontman doctor
```

## CLI

The CLI emits structured JSON for project and workflow records. Run `frontman --help` for all options.

```powershell
frontman init todo-api --repo .\todo-api --budget 80000
frontman list
frontman submit PROJECT_UUID "Build a JSON API for managing todo items"
frontman status PROJECT_UUID
frontman artifacts PROJECT_UUID --verify
frontman approve GATE_UUID --feedback "Reviewed and approved"
frontman run PROJECT_UUID
frontman tasks PROJECT_UUID
frontman logs PROJECT_UUID
frontman recover PROJECT_UUID
```

Other commands include `inspect`, `reject`, `config`, and `doctor`. A workflow can pause at a human approval gate. Inspect its pending gates, resolve the gate, then run the project again. The final delivery gate must be approved before delivery.

## Control Center API

The optional local HTTP API exposes persisted project, workflow, task, approval, artifact, and log data to the Control Center. Install the web extra and start the service from the repository environment:

```powershell
python -m pip install -e ".[web]"
frontman serve --port 8000
```

The service binds to `127.0.0.1` and its OpenAPI reference is available at `http://127.0.0.1:8000/docs`. Workflow mutations call `FactoryOrchestrator`; the API does not maintain a separate database. Live agent presence and event streaming are not available yet.

The Next.js dashboard lives in [frontend/](frontend/README.md). Start it after the API with `cd frontend; npm install; npm run dev`.

## Testing

Use a dedicated disposable PostgreSQL database for database tests. Set `TEST_DATABASE_URL` explicitly; never point migration downgrade tests at a development database.

```powershell
$env:TEST_DATABASE_URL = "postgresql+psycopg://frontman:frontman_dev_only@localhost:5432/frontman_test"
ruff check .
ruff format --check .
mypy src/
pytest -v
```

See the [verification backlog](docs/development/VERIFICATION_BACKLOG.md) for recorded checks and outstanding runtime verification.

## Documentation and example

- [Architecture](docs/development/ARCHITECTURE.md)
- [CLI reference](docs/development/CLI_REFERENCE.md)
- [Developer guide](docs/development/DEVELOPER_GUIDE.md)
- [Deterministic Todo API mission](examples/todo_api_mission/README.md)

The Todo API mission manifest describes an example flow. The current CLI accepts its idea as text and does not load the manifest directly.
