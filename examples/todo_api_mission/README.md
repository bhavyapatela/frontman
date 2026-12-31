# Deterministic Todo API Mission

This mission is a repeatable local walkthrough and automated offline end-to-end test for FRONTMAN's project lifecycle. `mission.yaml` holds the mission name, deterministic provider mode, idea text, acceptance criteria, verification commands, and required approval gates.

## Mission

Create a small JSON HTTP API for managing todo items. The service must support creating, listing, completing, and deleting items. Each item has an identifier, title, completion flag, and creation timestamp. Validate titles, return consistent JSON errors, and include automated tests for normal and invalid requests. Keep persistence simple and document how to run the service and tests.

## Automated Offline E2E Test

`tests/test_example_mission.py` parses `mission.yaml` using Python's standard library (no third-party YAML dependency) and exercises the full offline lifecycle against a temporary Git repository using `FactoryOrchestrator.for_testing`, `DeterministicMockProvider`, `VerificationRunner`, `SecurityReviewerAgent`, `IntegrationCoordinator`, and `ApprovalManager`:

1. `create_project` registers the temporary repository (`todo-api`).
2. `submit_idea` runs the planner and pauses at `spec_arch` (`WorkflowStage.GATE_SPEC_ARCH`).
3. `resolve_approval` approves `spec_arch`; `run_project` generates architecture and the dependency-aware task plan, pausing at `task_plan` (`WorkflowStage.GATE_TASK_PLAN`).
4. `resolve_approval` approves `task_plan`; `run_project` executes tasks in Git worktrees, runs verification and security review, merges to `frontman/integration`, and pauses at `final_delivery` (`WorkflowStage.GATE_DELIVERY`).
5. `get_task_diff` inspects task branch diffs against `main` prior to delivery cleanup.
6. `deliver_project` fails closed before `final_delivery` approval, then succeeds once approved—merging `frontman/integration` into `main`, cleaning up merged task worktrees, and persisting a `DeliveryReport` and checksummed `DELIVERY_REPORT` artifact.
7. `list_artifacts(..., verify_checksums=True)`, `get_artifact`, `list_checkpoints`, and `list_verification_evidence` verify checksum integrity, persisted stage history, and verification evidence.

## CLI Walkthrough (PostgreSQL Required)

The CLI does not load `mission.yaml` directly; copy its `idea` text into `frontman submit`. Set `USE_MOCK_LLM=true` in `.env` to use `DeterministicMockProvider` while keeping PostgreSQL configured for persisted workflow state.

1. Verify configuration and database connectivity:
   ```powershell
   frontman doctor
   ```
2. Register a clean Git repository:
   ```powershell
   frontman init todo-api --repo PATH --budget 250000
   ```
3. Submit the mission text from `mission.yaml`:
   ```powershell
   frontman submit PROJECT_ID "Build a small JSON HTTP API for managing todo items..."
   ```
4. Inspect generated requirements/spec artifacts and review their full contents:
   ```powershell
   frontman artifacts PROJECT_ID --verify
   frontman artifact-show PROJECT_ID ARTIFACT_ID
   ```
5. Review and resolve the `spec_arch` gate (or reject with required feedback), then advance:
   ```powershell
   frontman inspect PROJECT_ID
   frontman approve GATE_ID --feedback "Approved specification"
   frontman run PROJECT_ID
   ```
6. Inspect the generated task plan and approve the `task_plan` gate:
   ```powershell
   frontman tasks PROJECT_ID
   frontman approve TASK_PLAN_GATE_ID --feedback "Approved task plan"
   frontman run PROJECT_ID
   ```
7. Inspect checkpoint history, verification evidence, and task branch diffs:
   ```powershell
   frontman history PROJECT_ID
   frontman verification PROJECT_ID
   frontman task-diff PROJECT_ID TASK_ID --base main
   ```
8. If a `high_risk` gate is raised, review security logs (`frontman logs PROJECT_ID --security`) before approving and resuming with `frontman run PROJECT_ID`.
9. Approve the `final_delivery` gate and execute final delivery:
   ```powershell
   frontman approve DELIVERY_GATE_ID --feedback "Ship todo-api"
   frontman deliver PROJECT_ID
   ```
10. Inspect final status, logs, checkpoints, and verified artifacts (append `--format text` for human-readable output):
    ```powershell
    frontman status PROJECT_ID --format text
    frontman logs PROJECT_ID
    frontman artifacts PROJECT_ID --verify
    ```

## Verification State

- `tests/test_example_mission.py` is `STATIC_VERIFIED` (`ruff check` and `ruff format --check` pass).
- Runtime execution of `tests/test_example_mission.py` and the live CLI + PostgreSQL walkthrough remain pending in `docs/development/VERIFICATION_BACKLOG.md` until executed in the target test/database environment.
