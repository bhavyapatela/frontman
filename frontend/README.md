# FRONTMAN Control Center

The Control Center is a separate Next.js application that reads and controls the existing FRONTMAN backend through its optional local HTTP API.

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

The browser app uses `http://127.0.0.1:8000` by default. Set `NEXT_PUBLIC_FRONTMAN_API_URL` in `.env.local` to change it. The API currently binds to loopback and accepts browser requests from the local Next.js origin.

## Current views

- **Overview:** persisted project totals, running workflows, pending approvals, completed and failed tasks, token totals, estimated cost, recent execution/security activity, and registered projects.
- **Projects:** searchable project registry and project creation for an existing local repository.
- **Project workspace:** current persisted workflow stage, tasks, approval gates, checksum-verified artifact metadata, execution records, security audit records, idea submission, workflow run, recovery, and delivery actions.
- **Approvals:** approve or reject persisted approval gates with a recorded review note.

The UI refreshes server state through polling. The usage chart groups persisted token records by day and shows the latest bounded record window. It does not claim live agent presence, historical cost totals, or stage durations because those are not currently exposed as complete persisted backend capabilities.

Run `npm run typecheck` and `npm run build` after installing dependencies.
