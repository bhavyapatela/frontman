# FRONTMAN

FRONTMAN is a local-first software engineering factory for coordinating AI-assisted work in an existing Git repository. It uses a Python orchestration backend, PostgreSQL persistence, human approval gates, isolated task worktrees, verification, security review, and serialized integration.

The repository also includes an optional local HTTP API and a separate Next.js Control Center. The browser app observes and operates the same backend records; it does not have its own database or execute agents in the browser.

## What it does

- Turns a software idea into requirements, specification, architecture, and a dependency-aware task plan.
- Pauses at specification, task-plan, high-risk, and final-delivery approval gates.
- Runs implementation tasks in per-task Git worktrees (with repo-locked, crash-safe re-attachment) and records task, artifact, approval, and execution state in PostgreSQL.
- Verifies task changes, scans for security findings (including unsafe YAML, shell/PowerShell flags, and UNC path escapes), and serializes integration before delivery.
- Persists token usage, estimated costs, checksummed workflow checkpoints, verification evidence, and delivery reports.
- Supports Groq (with single-layer circuit-breaker protection) and a deterministic mock provider for repeatable development.
- Provides a Typer CLI (`--format json|text`) and an optional local web control plane.

## Requirements

- Python 3.11 or newer
- Git
- PostgreSQL 16 (the included Compose file provides local development defaults)
- Node.js 20.9 or newer and npm for the optional Next.js app ([Next.js system requirements](https://nextjs.org/docs/app/getting-started/installation#system-requirements))

Docker Compose is optional if you already have a PostgreSQL server. Docker isolation for task execution is also optional.

## Install and configure

From the repository root in PowerShell:

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
Copy-Item .env.example .env
```

The supplied `.env.example` targets the local Compose database. For the included development defaults, start PostgreSQL and apply the migrations:

```powershell
docker compose up -d
alembic upgrade head
frontman doctor
```

Set `GROQ_API_KEY` to a provider key for Groq calls. To use the deterministic mock provider, set `USE_MOCK_LLM=true`; `DATABASE_URL` is still required because project and workflow state are persisted in PostgreSQL. Do not commit `.env` or place secrets in a repository used by agents.

## Quick start

Register an existing local repository. FRONTMAN returns a project UUID; use that ID for later commands.

```powershell
frontman init todo-api --repo .\todo-api --budget 80000
frontman list
frontman submit PROJECT_UUID "Build a small JSON API for managing todo items"
frontman inspect PROJECT_UUID
frontman artifacts PROJECT_UUID --verify
frontman artifact-show PROJECT_UUID ARTIFACT_UUID
```

The workflow can pause at approval gates (`spec_arch`, `task_plan`, `high_risk`, `final_delivery`). `inspect` reports pending gates; approve or reject by gate UUID, resume with `run`, inspect checkpoints/evidence/diffs, and finalize with `deliver`:

```powershell
frontman approve GATE_UUID --feedback "Reviewed and approved"
frontman run PROJECT_UUID
frontman status PROJECT_UUID --format text
frontman history PROJECT_UUID
frontman verification PROJECT_UUID
frontman tasks PROJECT_UUID
frontman task-diff PROJECT_UUID TASK_UUID
frontman logs PROJECT_UUID
frontman deliver PROJECT_UUID
```

Most data commands default to `--format json` and accept `--format text` for human-readable output; `doctor` defaults to `--format text` and accepts `--format json`. Use `frontman --help` for the full command list. See the [CLI reference](docs/development/CLI_REFERENCE.md) for options and examples.

## Control Center

The API and browser app are optional. In one terminal, from the repository root, install and start the loopback API:

```powershell
python -m pip install -e ".[web]"
frontman serve --port 8000
```

In another terminal, start the dashboard:

```powershell
Set-Location frontend
npm install
Copy-Item .env.example .env.local
npm run dev
```

Open `http://localhost:3000`. The API binds to `127.0.0.1`; its interactive OpenAPI page is at `http://127.0.0.1:8000/docs`. The browser API URL can be changed with `NEXT_PUBLIC_FRONTMAN_API_URL` in `frontend/.env.local`.

The Control Center reads persisted backend records via `GET /api/overview` (batched repository aggregation) and project-scoped routes for inspection, tasks, approvals, artifact metadata and full artifact content (`GET /api/projects/{project_id}/artifacts/{artifact_id}`), checkpoint stage history (`GET /api/projects/{project_id}/checkpoints`), verification evidence (`GET /api/projects/{project_id}/verification`), task branch/worktree diffs (`GET /api/projects/{project_id}/tasks/{task_id}/diff`), execution and security logs, token usage, recovery, and delivery. It refreshes through polling.

The local API has no user or role authentication. Keep it on loopback. Live agent presence, SSE/WebSocket push events, stage durations, and an unbounded historical cost chart are not implemented; the UI does not invent those values. See the [Control Center capability matrix](docs/development/CONTROL_CENTER_CAPABILITY_MATRIX.md) and [API reference](docs/development/API_REFERENCE.md).

## Testing and verification

Run repository checks from the root:

```powershell
ruff check .
ruff format --check .
mypy src/
pytest -v
```

Database integration tests require a separate disposable database. Set `TEST_DATABASE_URL` explicitly and confirm its database identity before running migrations or integration tests. Never point migration downgrade tests at a development database.

`tests/test_example_mission.py` provides an offline end-to-end test that loads `examples/todo_api_mission/mission.yaml` and runs the full `FactoryOrchestrator.for_testing` lifecycle in a temporary Git repository.

The frontend has independent checks:

```powershell
Set-Location frontend
npm run typecheck
npm run build
```

The committed verification backlog tracks which checks have actually passed versus which remain `STATIC_VERIFIED` or `BLOCKED` (for example, PostgreSQL tests requiring `TEST_DATABASE_URL`, `fastapi` runtime tests without `[web]` installed, or `frontend` builds without `node_modules`). A source file or test existing in the repository does not count as runtime evidence.

## Repository guide

- [Architecture](docs/development/ARCHITECTURE.md) — backend components, workflow, persistence, security hardening, and integration boundaries.
- [CLI reference](docs/development/CLI_REFERENCE.md) — command syntax, `--format json|text`, and examples.
- [HTTP API reference](docs/development/API_REFERENCE.md) — routes, payloads, read models, and local service constraints.
- [Developer guide](docs/development/DEVELOPER_GUIDE.md) — setup, `mypy` config, Windows test invocation, and operating practices.
- [Control Center capability matrix](docs/development/CONTROL_CENTER_CAPABILITY_MATRIX.md) — shipped capabilities and remaining backend gaps.
- [Control Center setup](frontend/README.md) — browser app commands and current views.
- [Verification backlog](docs/development/VERIFICATION_BACKLOG.md) — captured check results and blockers.
- [Todo API mission](examples/todo_api_mission/README.md) — deterministic-provider walkthrough and offline E2E test overview.

The Todo API mission YAML is not loaded by the CLI directly; submit its idea text with `frontman submit`, or run `tests/test_example_mission.py` for automated offline validation.
