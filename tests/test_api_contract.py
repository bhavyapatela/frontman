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
