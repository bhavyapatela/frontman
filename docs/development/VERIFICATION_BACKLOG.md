# FRONTMAN — Verification Backlog

## Wave 4+ Verification Summary

Wave 4+ backend, CLI, API, frontend, and documentation deliverables are committed on local `main` (`#218`–`#259`, with `#260`–`#261` finalizing governance and the commit ledger). Static verification (`ruff check`, `ruff format --check`, strict `mypy src/`, and `git diff --check`) passed with `0` errors. The non-DB `pytest` suite (`179 passed, 3 skipped, 10 deselected`) and frontend `tsc` + `next build` checks also passed during Wave 4 integration; `tests/test_example_mission.py` was added afterwards under a no-test-execution directive and is currently `STATIC_VERIFIED`.

### Latest Captured Checks

| Check | Scope | Result | Status |
| :--- | :--- | :--- | :--- |
| `.venv\Scripts\ruff.exe check .` | Entire Python `src/` and `tests/` tree | Passed (`All checks passed!`, exit `0`) | `STATIC_VERIFIED` |
| `.venv\Scripts\ruff.exe format --check .` | Entire Python `src/` and `tests/` tree | Passed (`102 files already formatted`, exit `0`) | `STATIC_VERIFIED` |
| `mypy src/` (strict via `pgAdmin` Python + `.venv\Lib\site-packages`) | All 57 source files in `src/frontman/` (`strict = true`) | Passed (`Success: no issues found in 57 source files`, exit `0`) | `STATIC_VERIFIED` |
| `git diff --check` | Working tree diff across Python, frontend, and Markdown docs | Passed (exit `0`) | `STATIC_VERIFIED` |
| Non-DB `pytest` suite (via `pgAdmin` Python + `--basetemp=.pytest-work`, prior to `tests/test_example_mission.py`) | `tests/test_cli.py`, `test_cli_rendering.py`, `test_scheduler.py` (including `test_scheduler_escalates_security_findings_and_approval_required`), `test_recovery.py`, `test_factory_e2e.py`, `test_factory_read_models.py`, `test_worktree.py`, `test_llm_resilience.py`, `test_safety_runner.py`, `test_security_audit.py`, and existing unit/workflow modules | Passed (`179 passed, 3 skipped, 10 deselected`) | `RUNTIME_VERIFIED` |
| `tests/test_example_mission.py` | Offline `examples/todo_api_mission/mission.yaml` E2E test (`ruff check` & `ruff format --check`) | Passed Ruff lint and format checks; `pytest` not run per explicit no-test-execution directive | `STATIC_VERIFIED` |
| Frontend `tsc --noEmit --incremental false` & `next build --webpack` | All 11 `.ts`/`.tsx` files in `frontend/src/` (including `page.tsx:110` JSX fix, `lib/api.ts`, `projects/[projectId]/page.tsx`) | Passed (`exit 0`, verified by Worker C) | `RUNTIME_VERIFIED` |

### Remaining Pending / Blocked Verification Items

| ID | Category | Command / Blocker | Reason / Required Action | Current Status |
| :--- | :--- | :--- | :--- | :--- |
| `VB-W4-01` | Offline Example Mission Runtime | `pytest -v tests/test_example_mission.py --basetemp=.pytest-work` | Added after the `"dont perform tests"` directive; execute locally to promote from `STATIC_VERIFIED` to `RUNTIME_VERIFIED` | `STATIC_VERIFIED` |
| `VB-W4-02` | PostgreSQL Integration & Migrations | `alembic upgrade head` / `downgrade base` and the 10 deselected DB tests (`test_db.py`, `test_db_extended.py`, `test_factory_e2e.py::test_postgresql_factory_e2e_and_skip_locked_claiming`) | Isolated `TEST_DATABASE_URL` and reachable PostgreSQL 16 test database not available in sandbox | `BLOCKED` |
| `VB-W4-03` | Control Center FastAPI Route Runtime | `pytest -v tests/test_api_contract.py` (3 skipped tests gated by `pytest.importorskip("fastapi")`) | `fastapi` / `uvicorn` (`[web]` extra) not installed in offline `.venv\Lib\site-packages` (PyPI unavailable) | `BLOCKED` |
| `VB-W4-04` | Local Git Commit Execution | `git add` / `git commit` for the 44 Wave 4+ commits (`#218`–`#261`) on local `main` | Commits `#218`–`#259` are committed locally on `main`; `#260` (mission/backlog update) and `#261` (`COMMIT_LEDGER.md` update) finalize the 44-commit Wave 4+ batch (`261 >= 257`) | `RUNTIME_VERIFIED` |

## Historical Baseline Reference (Pre-Wave 4)

Prior to Wave 4+, baseline `main` (`#217`, `a4db253`) exhibited:
- `tests/test_cli.py` collection failure due to invalid `min_length=1` on `typer.Argument`/`typer.Option`.
- `30` strict `mypy src/` errors across `llm/budget.py`, `security/audit.py`, `orchestrator/workflow.py`, `api/app.py`, and `cli/app.py`.
- `1` failing scheduler test (`test_scheduler_escalates_security_findings_and_approval_required` due to `_ClaimingSessionHarness._scalars`).
- `frontend/src/app/page.tsx:110` JSX syntax defect (`)}` instead of `))}`).

All four baseline defects are resolved on local `main` (`#218`–`#259`), and `.venv\Scripts\python.exe` remains an unusable WindowsApps alias on Windows (tests/mypy run via `pgAdmin` Python with `.venv\Lib\site-packages` and `src` on `sys.path` and `--basetemp=.pytest-work`).
