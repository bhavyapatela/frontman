# Deterministic Todo API Mission

This mission is a repeatable local walkthrough for FRONTMAN's project lifecycle. `mission.yaml` holds the idea and acceptance criteria. The current CLI does not load that manifest automatically, so copy its idea into `frontman submit`. Set `USE_MOCK_LLM=true` in `.env` to use the deterministic provider; FRONTMAN still needs a PostgreSQL database for persisted workflow state.

## Mission

Create a small JSON HTTP API for managing todo items. The service must support creating, listing, completing, and deleting items. Each item has an identifier, title, completion flag, and creation timestamp. Validate titles, return consistent JSON errors, and include automated tests for normal and invalid requests. Keep persistence simple and document how to run the service and tests.

## Walkthrough

1. Register a clean Git repository with `frontman init todo-api --repo PATH`.
2. Submit the mission text above with `frontman submit PROJECT_ID "Create a small JSON HTTP API for managing todo items..."`.
3. Inspect generated specification and architecture artifacts with `frontman artifacts PROJECT_ID --verify`.
4. Review and resolve the specification and task-plan approval gates with `frontman approve GATE_ID --feedback "Approved"` or `frontman reject GATE_ID --feedback "Clarify the acceptance criteria"`.
5. Resume the workflow with `frontman run PROJECT_ID`; inspect task progress with `frontman tasks PROJECT_ID`.
6. Review security or high-risk gates before approving them. Run the project's test command and verify task evidence.
7. Review the final delivery gate, approve it, and resume `frontman run PROJECT_ID`.
8. Inspect final status, logs, and checksummed artifacts with `frontman status PROJECT_ID`, `frontman logs PROJECT_ID`, and `frontman artifacts PROJECT_ID --verify`.

This example is deterministic at the provider boundary, while execution results still depend on the installed dependencies, repository environment, and verification commands configured for the mission. It is a walkthrough specification, not captured evidence that the complete runtime flow has passed.
