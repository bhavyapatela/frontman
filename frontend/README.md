# FRONTMAN Control Center

The Control Center is an optional Next.js browser client for the existing FRONTMAN backend. It reads persisted data and submits actions through the local HTTP API; it does not run agents or keep a separate workflow database.

## Requirements

- Node.js 20.9 or newer.
- FRONTMAN installed with its `web` extra and a configured PostgreSQL database.

## Run locally

Start the API from the repository root in one terminal:

```powershell
python -m pip install -e ".[web]"
frontman serve --port 8000
```

Install and start the frontend in another terminal:

```powershell
cd frontend
npm install
Copy-Item .env.example .env.local
npm run dev
```

Open `http://localhost:3000`. The browser app uses `http://127.0.0.1:8000` by default. Set `NEXT_PUBLIC_FRONTMAN_API_URL` in `.env.local` to change the API URL. The backend binds to loopback (`127.0.0.1`) and allows the local Next.js origins configured in its CORS policy.

## Views and data

- **Overview (`src/app/page.tsx`):** batched persisted project totals (`GET /api/overview`), active factory runs table, recent execution/security activity feed, bounded daily token usage chart, and project cards.
- **Projects (`src/app/projects/page.tsx`):** searchable project registry and repository registration form.
- **Project workspace (`src/app/projects/[projectId]/page.tsx`):**
  - Current workflow stage and persisted checkpoint history table (`GET /api/projects/{id}/checkpoints`).
  - Task list with expandable per-task Git branch/worktree diff inspection (`GET /api/projects/{id}/tasks/{task_id}/diff`).
  - Artifact metadata with integrity verification status and an expandable persisted artifact content viewer (`GET /api/projects/{id}/artifacts/{artifact_id}`).
  - Persisted verification evidence panel showing decision, summary, check return codes, and missing capabilities (`GET /api/projects/{id}/verification`).
  - Execution log, security audit findings, idea submission, workflow advance (`run`), `recover`, and `deliver` controls.
- **Approvals (`src/app/approvals/page.tsx`):** approve or reject persisted gates (`spec_arch`, `task_plan`, `high_risk`, `final_delivery`) with recorded review feedback.

The UI polls server state. It does not claim live agent presence, SSE/WebSocket push events, stage durations, or an unbounded historical cost timeline. The estimated cost shown in project and overview summaries is distinct from a per-day historical cost series.

## Checks

After installing dependencies, run:

```powershell
npm run typecheck
npm run build
```

Note: Frontend TypeScript compilation and Next.js production builds remain unverified in environments without installed `frontend/node_modules`. The Python API contract and route behavior are documented in [`../docs/development/API_REFERENCE.md`](../docs/development/API_REFERENCE.md), and current evidence/blockers are tracked in [`../docs/development/VERIFICATION_BACKLOG.md`](../docs/development/VERIFICATION_BACKLOG.md).
