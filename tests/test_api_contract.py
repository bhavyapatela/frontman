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
    assert ("POST", "/api/projects/{project_id}/recovery") in endpoints
    assert ("POST", "/api/projects/{project_id}/delivery") in endpoints
