from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Any, TypeAlias
from uuid import UUID

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
from starlette.responses import JSONResponse

from frontman.core.config import Settings, load_settings
from frontman.core.errors import FrontmanError
from frontman.orchestrator.factory import FactoryOrchestrator


class ProjectCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    repo_path: str = Field(min_length=1, max_length=1024)
    token_budget: int = Field(default=100_000, ge=1)


class IdeaRequest(BaseModel):
    idea: str = Field(min_length=1)


class ApprovalDecisionRequest(BaseModel):
    approved: bool
    feedback: str | None = None


def get_factory(settings: Settings | None = None) -> Iterator[FactoryOrchestrator]:
    effective_settings = settings or load_settings()
    with FactoryOrchestrator(settings=effective_settings) as factory:
        yield factory


def factory_dependency(request: Request) -> Iterator[FactoryOrchestrator]:
    settings = getattr(request.app.state, "frontman_settings", None)
    yield from get_factory(settings)


FactoryDependency: TypeAlias = Annotated[FactoryOrchestrator, Depends(factory_dependency)]


def _call_factory_method(
    factory: FactoryOrchestrator,
    method_name: str,
    *args: Any,
    **kwargs: Any,
) -> Any:
    method = getattr(factory, method_name, None)
    if not callable(method):
        raise HTTPException(
            status_code=501,
            detail=f"FactoryOrchestrator.{method_name} is not available",
        )
    return method(*args, **kwargs)


def create_app(*, settings: Settings | None = None) -> FastAPI:
    app = FastAPI(
        title="FRONTMAN Control Center API",
        version="0.1.0",
        description="Local HTTP adapter for persisted FRONTMAN workflow state.",
    )
    app.state.frontman_settings = settings
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://localhost:3000", "http://127.0.0.1:3000"],
        allow_credentials=False,
        allow_methods=["GET", "POST"],
        allow_headers=["Content-Type"],
    )

    @app.exception_handler(FrontmanError)
    async def handle_frontman_error(_request: Request, exc: FrontmanError) -> JSONResponse:
        status_code = 404 if exc.code.endswith("_NOT_FOUND") else 409
        return JSONResponse(status_code=status_code, content={"detail": exc.to_dict()})

    @app.get("/api/health")
    def health() -> dict[str, str]:
        return {"status": "ok", "service": "frontman-api"}

    @app.get("/api/overview")
    def overview(factory: FactoryDependency) -> Any:
        get_overview = getattr(factory, "get_overview", None)
        if callable(get_overview):
            return get_overview()

        projects = factory.list_projects()
        totals: dict[str, int] = {
            "projects": len(projects),
            "active_projects": 0,
            "running_workflows": 0,
            "pending_approvals": 0,
            "completed_tasks": 0,
            "failed_tasks": 0,
            "total_tokens": 0,
        }
        estimated_cost = Decimal("0")
        active_runs: list[dict[str, Any]] = []
        for project in projects:
            inspection = factory.inspect_project(project.id)
            if inspection.run_status == "running":
                totals["running_workflows"] += 1
                totals["active_projects"] += 1
                active_runs.append(
                    {
                        "project": project,
                        "stage": inspection.current_stage,
                        "run_status": inspection.run_status,
                    }
                )
            totals["pending_approvals"] += len(inspection.pending_gates)
            totals["completed_tasks"] += inspection.task_counts.get("completed", 0)
            totals["failed_tasks"] += inspection.task_counts.get("failed", 0)
            totals["total_tokens"] += inspection.total_tokens
            estimated_cost += inspection.cost_usd

        return {
            "totals": totals,
            "estimated_cost_usd": estimated_cost,
            "active_runs": active_runs,
            "projects": projects,
        }

    @app.get("/api/projects")
    def list_projects(factory: FactoryDependency) -> Any:
        return factory.list_projects()

    @app.post("/api/projects", status_code=201)
    def create_project(
        payload: ProjectCreateRequest,
        factory: FactoryDependency,
    ) -> Any:
        repo_path = Path(payload.repo_path).expanduser()
        if not repo_path.is_dir():
            raise HTTPException(status_code=422, detail="repo_path must be an existing directory")
        return factory.create_project(payload.name, repo_path, payload.token_budget)

    @app.get("/api/projects/{project_id}")
    def inspect_project(
        project_id: UUID,
        factory: FactoryDependency,
    ) -> Any:
        return factory.inspect_project(project_id)

    @app.post("/api/projects/{project_id}/ideas")
    async def submit_idea(
        project_id: UUID,
        payload: IdeaRequest,
        factory: FactoryDependency,
    ) -> Any:
        return await factory.submit_idea(project_id, payload.idea)

    @app.post("/api/projects/{project_id}/run")
    async def run_project(
        project_id: UUID,
        factory: FactoryDependency,
    ) -> Any:
        return await factory.run_project(project_id)

    @app.get("/api/projects/{project_id}/tasks")
    def list_tasks(
        project_id: UUID,
        factory: FactoryDependency,
    ) -> Any:
        return factory.list_tasks(project_id)

    @app.get("/api/projects/{project_id}/approvals")
    def list_approvals(
        project_id: UUID,
        factory: FactoryDependency,
        pending_only: bool = True,
    ) -> Any:
        return factory.list_approvals(project_id, pending_only=pending_only)

    @app.post("/api/approvals/{gate_id}/decision")
    def resolve_approval(
        gate_id: UUID,
        payload: ApprovalDecisionRequest,
        factory: FactoryDependency,
    ) -> Any:
        return factory.resolve_approval(
            gate_id,
            approved=payload.approved,
            feedback=payload.feedback,
        )

    @app.get("/api/projects/{project_id}/artifacts")
    def list_artifacts(
        project_id: UUID,
        factory: FactoryDependency,
        verify_checksums: bool = False,
    ) -> Any:
        return factory.list_artifacts(project_id, verify_checksums=verify_checksums)

    @app.get("/api/projects/{project_id}/artifacts/{artifact_id}")
    def get_artifact(
        project_id: UUID,
        artifact_id: UUID,
        factory: FactoryDependency,
        verify_checksum: bool = True,
    ) -> Any:
        return _call_factory_method(
            factory,
            "get_artifact",
            project_id,
            artifact_id,
            verify_checksum=verify_checksum,
        )

    @app.get("/api/projects/{project_id}/checkpoints")
    def list_checkpoints(
        project_id: UUID,
        factory: FactoryDependency,
        limit: Annotated[int, Query(ge=1, le=1000)] = 100,
    ) -> Any:
        return _call_factory_method(factory, "list_checkpoints", project_id, limit=limit)

    @app.get("/api/projects/{project_id}/verification")
    def list_verification_evidence(
        project_id: UUID,
        factory: FactoryDependency,
    ) -> Any:
        return _call_factory_method(factory, "list_verification_evidence", project_id)

    @app.get("/api/projects/{project_id}/tasks/{task_id}/diff")
    def get_task_diff(
        project_id: UUID,
        task_id: UUID,
        factory: FactoryDependency,
        base_branch: Annotated[str, Query(min_length=1)] = "frontman/integration",
    ) -> Any:
        return _call_factory_method(
            factory,
            "get_task_diff",
            project_id,
            task_id,
            base_branch=base_branch,
        )

    @app.get("/api/projects/{project_id}/usage")
    def list_usage(
        project_id: UUID,
        factory: FactoryDependency,
        limit: Annotated[int, Query(ge=1, le=5000)] = 500,
    ) -> Any:
        return factory.list_usage(project_id, limit=limit)

    @app.get("/api/projects/{project_id}/logs")
    def list_logs(
        project_id: UUID,
        factory: FactoryDependency,
        security: bool = False,
        limit: Annotated[int, Query(ge=1, le=1000)] = 100,
    ) -> Any:
        return factory.list_logs(project_id, security=security, limit=limit)

    @app.post("/api/projects/{project_id}/recovery")
    def recover_project(
        project_id: UUID,
        factory: FactoryDependency,
    ) -> Any:
        return factory.recover_project(project_id)

    @app.post("/api/projects/{project_id}/delivery")
    async def deliver_project(
        project_id: UUID,
        factory: FactoryDependency,
    ) -> Any:
        return await factory.deliver_project(project_id)

    return app


app = create_app()
