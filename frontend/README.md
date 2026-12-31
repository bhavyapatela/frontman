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

Open `http://localhost:3000`. The browser app uses `http://127.0.0.1:8000` by default. Set `NEXT_PUBLIC_FRONTMAN_API_URL` in `.env.local` to change the API URL. The backend currently binds to loopback and allows the local Next.js origins configured in its CORS policy.

## Views and data

- **Overview:** persisted project totals, running workflows, pending approvals, task counts, token totals, estimated cost, recent execution/security activity, and registered projects.
- **Projects:** searchable project registry and creation for an existing local repository.
- **Project workspace:** current workflow stage, tasks, approval gates, artifact metadata and checksum status, execution and security records, idea submission, workflow run, recovery, and delivery actions.
- **Approvals:** approve or reject persisted gates with a recorded review note.
- **Usage:** token counts grouped by day from the latest bounded usage-record window returned by the API.

The UI polls server state. It does not claim live agent presence, push events, stage durations, artifact-content access, or a complete historical cost timeline. The estimated cost shown in project/overview summaries is distinct from a per-day historical cost series.

## Checks

After installing dependencies, run:

```powershell
npm run typecheck
npm run build
```

The Python API contract and route behavior are documented in [`../docs/development/API_REFERENCE.md`](../docs/development/API_REFERENCE.md). The current evidence and unavailable runtime checks are tracked in [`../docs/development/VERIFICATION_BACKLOG.md`](../docs/development/VERIFICATION_BACKLOG.md).
