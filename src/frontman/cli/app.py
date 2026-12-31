import asyncio
import json
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import typer

from frontman import __version__
from frontman.core.config import Settings, load_settings
from frontman.core.errors import FrontmanError
from frontman.db.session import DatabaseSessionManager, get_db_identity
from frontman.orchestrator.factory import FactoryOrchestrator

app = typer.Typer(
    name="frontman",
    help="FRONTMAN: AI-powered software engineering orchestration system.",
    no_args_is_help=True,
)
_REPO_OPTION = typer.Option(Path("."), "--repo", help="Target Git repository")


def _version_callback(value: bool) -> None:
    if value:
        typer.echo(f"frontman {__version__}")
        raise typer.Exit()


@app.callback()
def main(
    version: bool = typer.Option(
        False,
        "--version",
        "-v",
        help="Show the application version and exit.",
        callback=_version_callback,
        is_eager=True,
    ),
) -> None:
    return None


def _emit(value: Any) -> None:
    if hasattr(value, "model_dump"):
        value = value.model_dump(mode="json")
    elif isinstance(value, list):
        value = [
            item.model_dump(mode="json") if hasattr(item, "model_dump") else item for item in value
        ]
    typer.echo(json.dumps(value, indent=2, sort_keys=True, default=str))


def _project_id(value: str, *, param_hint: str = "PROJECT") -> uuid.UUID:
    try:
        return uuid.UUID(value)
    except ValueError as exc:
        raise typer.BadParameter("must be a valid UUID", param_hint=param_hint) from exc


def _require_non_empty(value: str, *, param_hint: str) -> str:
    stripped = value.strip()
    if not stripped:
        raise typer.BadParameter("must not be empty", param_hint=param_hint)
    return stripped


@contextmanager
def _factory() -> Iterator[FactoryOrchestrator]:
    try:
        settings = load_settings()
        with FactoryOrchestrator(settings=settings) as factory:
            yield factory
    except FrontmanError as exc:
        typer.echo(f"Error [{exc.code}]: {exc.message}", err=True)
        raise typer.Exit(1) from exc


def _settings() -> Settings:
    try:
        return load_settings()
    except FrontmanError as exc:
        typer.echo(f"Error [{exc.code}]: {exc.message}", err=True)
        raise typer.Exit(1) from exc


@app.command("doctor")
def doctor() -> None:
    """Check configuration and database connectivity without exposing secrets."""
    settings = _settings()
    try:
        with DatabaseSessionManager(settings.database_url) as manager:
            if not manager.ping():
                typer.echo("Database: unavailable", err=True)
                raise typer.Exit(1)
    except FrontmanError as exc:
        typer.echo(f"Database: unavailable [{exc.code}]", err=True)
        raise typer.Exit(1) from exc
    typer.echo("Configuration: OK\nDatabase: OK")


@app.command("init")
def init(
    name: str = typer.Argument(..., help="Project name"),
    repo_path: Path = _REPO_OPTION,
    token_budget: int = typer.Option(100_000, "--budget", min=1, help="Project token budget"),
) -> None:
    """Register a repository as a FRONTMAN project."""
    clean_name = _require_non_empty(name, param_hint="NAME")
    if not repo_path.exists() or not repo_path.is_dir():
        raise typer.BadParameter(
            "repository path must be an existing directory", param_hint="--repo"
        )
    with _factory() as factory:
        _emit(factory.create_project(clean_name, repo_path, token_budget))


@app.command("list")
def list_projects() -> None:
    """List registered projects."""
    with _factory() as factory:
        _emit(factory.list_projects())


@app.command("inspect")
def inspect(project: str = typer.Argument(..., help="Project UUID")) -> None:
    """Show a project's workflow, gates, tasks, and artifacts."""
    project_id = _project_id(project)
    with _factory() as factory:
        _emit(factory.inspect_project(project_id))


@app.command("submit")
def submit(
    project: str = typer.Argument(..., help="Project UUID"),
    idea: str = typer.Argument(..., help="Idea to submit"),
) -> None:
    """Submit an idea to a project workflow."""
    project_id = _project_id(project)
    clean_idea = _require_non_empty(idea, param_hint="IDEA")
    with _factory() as factory:
        _emit(asyncio.run(factory.submit_idea(project_id, clean_idea)))


@app.command("run")
def run_project(project: str = typer.Argument(..., help="Project UUID")) -> None:
    """Advance a project workflow and execute ready tasks."""
    project_id = _project_id(project)
    with _factory() as factory:
        _emit(asyncio.run(factory.run_project(project_id)))


@app.command("approve")
def approve(
    gate_id: str = typer.Argument(..., help="Approval gate UUID"),
    feedback: str | None = typer.Option(None, "--feedback", help="Optional review feedback"),
) -> None:
    """Approve a pending human approval gate."""
    parsed_gate_id = _project_id(gate_id, param_hint="GATE_ID")
    with _factory() as factory:
        _emit(factory.resolve_approval(parsed_gate_id, approved=True, feedback=feedback))


@app.command("reject")
def reject(
    gate_id: str = typer.Argument(..., help="Approval gate UUID"),
    feedback: str = typer.Option(..., "--feedback", help="Reason for rejection"),
) -> None:
    """Reject a pending human approval gate with feedback."""
    parsed_gate_id = _project_id(gate_id, param_hint="GATE_ID")
    clean_feedback = _require_non_empty(feedback, param_hint="--feedback")
    with _factory() as factory:
        _emit(factory.resolve_approval(parsed_gate_id, approved=False, feedback=clean_feedback))


@app.command("tasks")
def tasks(project: str = typer.Argument(..., help="Project UUID")) -> None:
    """List a project's tasks and their statuses."""
    project_id = _project_id(project)
    with _factory() as factory:
        _emit(factory.list_tasks(project_id))


@app.command("artifacts")
def artifacts(
    project: str = typer.Argument(..., help="Project UUID"),
    verify: bool = typer.Option(False, "--verify", help="Verify artifact checksums"),
) -> None:
    """List project artifacts, optionally checking integrity."""
    project_id = _project_id(project)
    with _factory() as factory:
        _emit(factory.list_artifacts(project_id, verify_checksums=verify))


@app.command("status")
def status(project: str = typer.Argument(..., help="Project UUID")) -> None:
    """Show the current project workflow status."""
    project_id = _project_id(project)
    with _factory() as factory:
        inspection = factory.inspect_project(project_id)
        _emit(
            {
                "project_id": str(inspection.project.id),
                "project_name": inspection.project.name,
                "stage": inspection.current_stage,
                "run_status": inspection.run_status,
                "pending_gates": len(inspection.pending_gates),
                "total_tasks": inspection.total_tasks,
                "completed_tasks": inspection.completed_tasks,
                "task_counts": inspection.task_counts,
                "total_tokens": inspection.total_tokens,
                "cost_usd": inspection.cost_usd,
                "last_error": inspection.last_error,
            }
        )


@app.command("logs")
def logs(
    project: str = typer.Argument(..., help="Project UUID"),
    limit: int = typer.Option(100, "--limit", min=1, max=1000, help="Maximum entries"),
) -> None:
    """List project execution and audit logs."""
    project_id = _project_id(project)
    with _factory() as factory:
        _emit(factory.list_logs(project_id, limit=limit))


@app.command("recover")
def recover(project: str = typer.Argument(..., help="Project UUID")) -> None:
    """Reconcile persisted workflow state and recover a project."""
    project_id = _project_id(project)
    with _factory() as factory:
        _emit(factory.recover_project(project_id))


@app.command("config")
def config() -> None:
    """Show effective non-secret configuration."""
    settings = _settings()
    _emit(
        {
            "database": "configured",
            "database_target": str(get_db_identity(settings.database_url)),
            "groq_api_key": "configured" if settings.groq_api_key.get_secret_value() else "missing",
            "groq_default_model": settings.groq_default_model,
            "max_concurrency": settings.max_concurrency,
            "default_token_budget": settings.default_token_budget,
            "use_mock_llm": settings.use_mock_llm,
            "docker_isolation_enabled": settings.docker_isolation_enabled,
            "max_workflow_iterations": settings.max_workflow_iterations,
        }
    )


@app.command("serve")
def serve(
    port: int = typer.Option(8000, "--port", min=1, max=65535, help="Local API port"),
) -> None:
    """Run the local HTTP API for the FRONTMAN Control Center."""
    try:
        import uvicorn

        from frontman.api.app import create_app
    except ImportError as exc:
        typer.echo('Install the web extra with: pip install -e ".[web]"', err=True)
        raise typer.Exit(1) from exc

    uvicorn.run(create_app(), host="127.0.0.1", port=port, log_level="info")
