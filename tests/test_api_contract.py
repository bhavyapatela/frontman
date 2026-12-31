from uuid import UUID

import pytest

pytest.importorskip("fastapi")


def test_control_center_api_exposes_factory_capabilities() -> None:
    from frontman.api.app import create_app

    app = create_app()
    endpoints = {
        (method, route.path)
        for route in app.routes
        if hasattr(route, "methods")
        for method in route.methods
    }

    assert ("GET", "/api/overview") in endpoints
    assert ("POST", "/api/projects") in endpoints
    assert ("POST", "/api/projects/{project_id}/ideas") in endpoints
    assert ("POST", "/api/projects/{project_id}/run") in endpoints
    assert ("POST", "/api/approvals/{gate_id}/decision") in endpoints
    assert ("GET", "/api/projects/{project_id}/logs") in endpoints
    assert ("GET", "/api/projects/{project_id}/usage") in endpoints
    assert ("POST", "/api/projects/{project_id}/recovery") in endpoints
    assert ("POST", "/api/projects/{project_id}/delivery") in endpoints
    assert ("GET", "/api/projects/{project_id}/artifacts/{artifact_id}") in endpoints
    assert ("GET", "/api/projects/{project_id}/checkpoints") in endpoints
    assert ("GET", "/api/projects/{project_id}/verification") in endpoints
    assert ("GET", "/api/projects/{project_id}/tasks/{task_id}/diff") in endpoints


def test_api_overview_uses_factory_data_without_a_database() -> None:
    pytest.importorskip("httpx")
    from fastapi.testclient import TestClient

    from frontman.api.app import create_app, factory_dependency

    class FactoryStub:
        def list_projects(self) -> list[object]:
            return []

    app = create_app()
    app.dependency_overrides[factory_dependency] = FactoryStub
    with TestClient(app) as client:
        response = client.get("/api/overview")

    assert response.status_code == 200
    assert response.json()["totals"]["projects"] == 0
    assert response.json()["active_runs"] == []


def test_api_overview_and_read_routes_delegate_to_factory_methods() -> None:
    pytest.importorskip("httpx")
    from fastapi.testclient import TestClient

    from frontman.api.app import create_app, factory_dependency
    from frontman.core.errors import DatabaseError

    project_id = "00000000-0000-0000-0000-000000000001"
    artifact_id = "00000000-0000-0000-0000-000000000002"
    task_id = "00000000-0000-0000-0000-000000000003"
    missing_id = "00000000-0000-0000-0000-000000000099"

    class RichFactoryStub:
        def get_overview(self) -> dict[str, object]:
            return {
                "totals": {
                    "projects": 2,
                    "active_projects": 1,
                    "running_workflows": 1,
                    "pending_approvals": 0,
                    "completed_tasks": 3,
                    "failed_tasks": 0,
                    "total_tokens": 500,
                },
                "estimated_cost_usd": "0.0012",
                "active_runs": [],
                "projects": [],
            }

        def get_artifact(
            self, pid: UUID, aid: UUID, *, verify_checksum: bool = True
        ) -> dict[str, object]:
            if str(aid) == missing_id:
                raise DatabaseError("Artifact missing", code="ARTIFACT_NOT_FOUND")
            return {
                "id": str(aid),
                "project_id": str(pid),
                "type": "spec",
                "version": 1,
                "checksum": "sha256:abc",
                "is_approved": True,
                "integrity_valid": verify_checksum,
                "created_at": "2026-01-01T00:00:00Z",
                "content": "# Spec content",
            }

        def list_checkpoints(self, pid: UUID, *, limit: int = 100) -> list[dict[str, object]]:
            return [
                {
                    "id": artifact_id,
                    "run_id": task_id,
                    "project_id": str(pid),
                    "step_index": 1,
                    "stage": "planning",
                    "checksum": "sha256:cp",
                    "created_at": "2026-01-01T00:00:00Z",
                    "limit_echo": limit,
                }
            ]

        def list_verification_evidence(self, pid: UUID) -> list[dict[str, object]]:
            return [
                {
                    "artifact_id": artifact_id,
                    "version": 1,
                    "checksum": "sha256:ver",
                    "integrity_valid": True,
                    "decision": "PASS",
                    "summary": "pytest=passed",
                    "checks": [{"name": "pytest", "status": "passed", "returncode": 0}],
                    "missing_capabilities": [],
                    "created_at": "2026-01-01T00:00:00Z",
                }
            ]

        def get_task_diff(
            self, pid: UUID, tid: UUID, *, base_branch: str = "frontman/integration"
        ) -> dict[str, object]:
            return {
                "task_id": str(tid),
                "project_id": str(pid),
                "branch_name": "frontman/task-1",
                "worktree_path": "/tmp/wt",
                "base_branch": base_branch,
                "changed_files": ["src/main.py"],
                "diff_stat": " src/main.py | 2 ++",
                "patch": "+pass",
                "truncated": False,
            }

    app = create_app()
    app.dependency_overrides[factory_dependency] = RichFactoryStub
    with TestClient(app) as client:
        ov = client.get("/api/overview")
        assert ov.status_code == 200
        assert ov.json()["totals"]["projects"] == 2

        art = client.get(
            f"/api/projects/{project_id}/artifacts/{artifact_id}?verify_checksum=false"
        )
        assert art.status_code == 200
        assert art.json()["content"] == "# Spec content"
        assert art.json()["integrity_valid"] is False

        art_404 = client.get(f"/api/projects/{project_id}/artifacts/{missing_id}")
        assert art_404.status_code == 404

        cps = client.get(f"/api/projects/{project_id}/checkpoints?limit=25")
        assert cps.status_code == 200
        assert cps.json()[0]["limit_echo"] == 25

        ver = client.get(f"/api/projects/{project_id}/verification")
        assert ver.status_code == 200
        assert ver.json()[0]["decision"] == "PASS"

        diff = client.get(f"/api/projects/{project_id}/tasks/{task_id}/diff?base_branch=main")
        assert diff.status_code == 200
        assert diff.json()["base_branch"] == "main"
        assert diff.json()["changed_files"] == ["src/main.py"]
