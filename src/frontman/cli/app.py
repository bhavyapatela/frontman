import asyncio
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import typer

from frontman import __version__
from frontman.cli.rendering import (
    DoctorCheckItem,
    DoctorReport,
    OutputFormat,
    render_doctor_report,
    render_error,
    render_output,
)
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
_FORMAT_JSON_OPTION = typer.Option(
    OutputFormat.JSON,
    "--format",
    case_sensitive=False,
    help="Output format (json or text)",
)
_FORMAT_TEXT_OPTION = typer.Option(
    OutputFormat.TEXT,
    "--format",
    case_sensitive=False,
    help="Output format (text or json)",
)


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


def _emit(
    value: Any,
    *,
    output_format: OutputFormat = OutputFormat.JSON,
    title: str | None = None,
) -> None:
    typer.echo(render_output(value, output_format=output_format, title=title))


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


def _call_factory_method(
    factory: FactoryOrchestrator,
    method_name: str,
    *args: Any,
    **kwargs: Any,
) -> Any:
    method = getattr(factory, method_name, None)
    if not callable(method):
        raise FrontmanError(
            f"FactoryOrchestrator.{method_name} is not available.",
            code="UNSUPPORTED_OPERATION",
            recoverable=False,
        )
    return method(*args, **kwargs)


@contextmanager
def _factory() -> Iterator[FactoryOrchestrator]:
    try:
        settings = load_settings()
        with FactoryOrchestrator(settings=settings) as factory:
            yield factory
    except FrontmanError as exc:
        typer.echo(render_error(exc), err=True)
        raise typer.Exit(1) from exc


def _settings() -> Settings:
    try:
        return load_settings()
    except FrontmanError as exc:
        typer.echo(render_error(exc), err=True)
        raise typer.Exit(1) from exc


@app.command("doctor")
def doctor(
    output_format: OutputFormat = _FORMAT_TEXT_OPTION,
) -> None:
    """Check configuration and database connectivity without exposing secrets."""
    settings = _settings()
    checks = [DoctorCheckItem(name="Configuration", status="ok", ok=True)]
    as_json = output_format == OutputFormat.JSON
    try:
        with DatabaseSessionManager(settings.database_url) as manager:
            if not manager.ping():
                checks.append(DoctorCheckItem(name="Database", status="unavailable", ok=False))
                report = DoctorReport(overall_ok=False, checks=checks)
                typer.echo(render_doctor_report(report, as_json=as_json), err=True)
                raise typer.Exit(1)
    except FrontmanError as exc:
        checks.append(
            DoctorCheckItem(
                name="Database",
                status=f"unavailable [{exc.code}]",
                ok=False,
                detail=exc.message,
            )
        )
        report = DoctorReport(overall_ok=False, checks=checks)
        typer.echo(render_doctor_report(report, as_json=as_json), err=True)
        raise typer.Exit(1) from exc

    checks.append(DoctorCheckItem(name="Database", status="ok", ok=True))
    report = DoctorReport(overall_ok=True, checks=checks)
    typer.echo(render_doctor_report(report, as_json=as_json))


@app.command("init")
def init(
    name: str = typer.Argument(..., help="Project name"),
    repo_path: Path = _REPO_OPTION,
    token_budget: int = typer.Option(100_000, "--budget", min=1, help="Project token budget"),
    output_format: OutputFormat = _FORMAT_JSON_OPTION,
) -> None:
    """Register a repository as a FRONTMAN project."""
    clean_name = _require_non_empty(name, param_hint="NAME")
    if not repo_path.exists() or not repo_path.is_dir():
        raise typer.BadParameter(
            "repository path must be an existing directory", param_hint="--repo"
        )
    with _factory() as factory:
        _emit(
            factory.create_project(clean_name, repo_path, token_budget),
            output_format=output_format,
        )


@app.command("list")
def list_projects(
    output_format: OutputFormat = _FORMAT_JSON_OPTION,
) -> None:
    """List registered projects."""
    with _factory() as factory:
        _emit(factory.list_projects(), output_format=output_format, title="Projects")


@app.command("inspect")
def inspect(
    project: str = typer.Argument(..., help="Project UUID"),
    output_format: OutputFormat = _FORMAT_JSON_OPTION,
) -> None:
    """Show a project's workflow, gates, tasks, and artifacts."""
    project_id = _project_id(project)
    with _factory() as factory:
        _emit(factory.inspect_project(project_id), output_format=output_format)


@app.command("submit")
def submit(
    project: str = typer.Argument(..., help="Project UUID"),
    idea: str = typer.Argument(..., help="Idea to submit"),
    output_format: OutputFormat = _FORMAT_JSON_OPTION,
) -> None:
    """Submit an idea to a project workflow."""
    project_id = _project_id(project)
    clean_idea = _require_non_empty(idea, param_hint="IDEA")
    with _factory() as factory:
        _emit(asyncio.run(factory.submit_idea(project_id, clean_idea)), output_format=output_format)


@app.command("run")
def run_project(
    project: str = typer.Argument(..., help="Project UUID"),
    output_format: OutputFormat = _FORMAT_JSON_OPTION,
) -> None:
    """Advance a project workflow and execute ready tasks."""
    project_id = _project_id(project)
    with _factory() as factory:
        _emit(asyncio.run(factory.run_project(project_id)), output_format=output_format)


@app.command("approve")
def approve(
    gate_id: str = typer.Argument(..., help="Approval gate UUID"),
    feedback: str | None = typer.Option(None, "--feedback", help="Optional review feedback"),
    output_format: OutputFormat = _FORMAT_JSON_OPTION,
) -> None:
    """Approve a pending human approval gate."""
    parsed_gate_id = _project_id(gate_id, param_hint="GATE_ID")
    with _factory() as factory:
        _emit(
            factory.resolve_approval(parsed_gate_id, approved=True, feedback=feedback),
            output_format=output_format,
        )


@app.command("reject")
def reject(
    gate_id: str = typer.Argument(..., help="Approval gate UUID"),
    feedback: str = typer.Option(..., "--feedback", help="Reason for rejection"),
    output_format: OutputFormat = _FORMAT_JSON_OPTION,
) -> None:
    """Reject a pending human approval gate with feedback."""
    parsed_gate_id = _project_id(gate_id, param_hint="GATE_ID")
    clean_feedback = _require_non_empty(feedback, param_hint="--feedback")
    with _factory() as factory:
        _emit(
            factory.resolve_approval(parsed_gate_id, approved=False, feedback=clean_feedback),
            output_format=output_format,
        )


@app.command("tasks")
def tasks(
    project: str = typer.Argument(..., help="Project UUID"),
    output_format: OutputFormat = _FORMAT_JSON_OPTION,
) -> None:
    """List a project's tasks and their statuses."""
    project_id = _project_id(project)
    with _factory() as factory:
        _emit(factory.list_tasks(project_id), output_format=output_format, title="Tasks")


@app.command("artifacts")
def artifacts(
    project: str = typer.Argument(..., help="Project UUID"),
    verify: bool = typer.Option(False, "--verify", help="Verify artifact checksums"),
    show: str | None = typer.Option(None, "--show", help="Show full content for artifact UUID"),
    output_format: OutputFormat = _FORMAT_JSON_OPTION,
) -> None:
    """List project artifacts, or inspect a single artifact with --show."""
    project_id = _project_id(project)
    artifact_id = _project_id(show, param_hint="--show") if show is not None else None
    with _factory() as factory:
        if artifact_id is not None:
            _emit(
                _call_factory_method(
                    factory,
                    "get_artifact",
                    project_id,
                    artifact_id,
                    verify_checksum=verify,
                ),
                output_format=output_format,
            )
            return
        _emit(
            factory.list_artifacts(project_id, verify_checksums=verify),
            output_format=output_format,
            title="Artifacts",
        )


@app.command("artifact-show")
def artifact_show(
    project: str = typer.Argument(..., help="Project UUID"),
    artifact_id: str = typer.Argument(..., help="Artifact UUID"),
    verify: bool = typer.Option(True, "--verify/--no-verify", help="Verify artifact checksum"),
    output_format: OutputFormat = _FORMAT_JSON_OPTION,
) -> None:
    """Show full persisted content and integrity metadata for an artifact."""
    parsed_project_id = _project_id(project)
    parsed_artifact_id = _project_id(artifact_id, param_hint="ARTIFACT_ID")
    with _factory() as factory:
        _emit(
            _call_factory_method(
                factory,
                "get_artifact",
                parsed_project_id,
                parsed_artifact_id,
                verify_checksum=verify,
            ),
            output_format=output_format,
        )


@app.command("history")
def history(
    project: str = typer.Argument(..., help="Project UUID"),
    limit: int = typer.Option(100, "--limit", min=1, max=1000, help="Maximum checkpoints"),
    output_format: OutputFormat = _FORMAT_JSON_OPTION,
) -> None:
    """List persisted workflow checkpoints for a project."""
    project_id = _project_id(project)
    with _factory() as factory:
        _emit(
            _call_factory_method(factory, "list_checkpoints", project_id, limit=limit),
            output_format=output_format,
            title="Checkpoints",
        )


@app.command("verification")
def verification(
    project: str = typer.Argument(..., help="Project UUID"),
    output_format: OutputFormat = _FORMAT_JSON_OPTION,
) -> None:
    """Show persisted verification evidence summaries for a project."""
    project_id = _project_id(project)
    with _factory() as factory:
        _emit(
            _call_factory_method(factory, "list_verification_evidence", project_id),
            output_format=output_format,
            title="Verification Evidence",
        )


@app.command("task-diff")
def task_diff(
    project: str = typer.Argument(..., help="Project UUID"),
    task_id: str = typer.Argument(..., help="Task UUID"),
    base: str = typer.Option(
        "frontman/integration",
        "--base",
        help="Base branch to compare the task branch against",
    ),
    output_format: OutputFormat = _FORMAT_JSON_OPTION,
) -> None:
    """Inspect the Git diff for a task branch or worktree."""
    parsed_project_id = _project_id(project)
    parsed_task_id = _project_id(task_id, param_hint="TASK_ID")
    clean_base = _require_non_empty(base, param_hint="--base")
    with _factory() as factory:
        _emit(
            _call_factory_method(
                factory,
                "get_task_diff",
                parsed_project_id,
                parsed_task_id,
                base_branch=clean_base,
            ),
            output_format=output_format,
        )


@app.command("deliver")
def deliver(
    project: str = typer.Argument(..., help="Project UUID"),
    output_format: OutputFormat = _FORMAT_JSON_OPTION,
) -> None:
    """Execute final project delivery after delivery gate approval."""
    project_id = _project_id(project)
    with _factory() as factory:
        _emit(asyncio.run(factory.deliver_project(project_id)), output_format=output_format)


@app.command("status")
def status(
    project: str = typer.Argument(..., help="Project UUID"),
    output_format: OutputFormat = _FORMAT_JSON_OPTION,
) -> None:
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
            },
            output_format=output_format,
            title="Project Status",
        )


@app.command("logs")
def logs(
    project: str = typer.Argument(..., help="Project UUID"),
    limit: int = typer.Option(100, "--limit", min=1, max=1000, help="Maximum entries"),
    security: bool = typer.Option(False, "--security", help="Show security audit logs"),
    output_format: OutputFormat = _FORMAT_JSON_OPTION,
) -> None:
    """List project execution and audit logs."""
    project_id = _project_id(project)
    with _factory() as factory:
        _emit(
            factory.list_logs(project_id, security=security, limit=limit),
            output_format=output_format,
            title="Logs",
        )


@app.command("recover")
def recover(
    project: str = typer.Argument(..., help="Project UUID"),
    output_format: OutputFormat = _FORMAT_JSON_OPTION,
) -> None:
    """Reconcile persisted workflow state and recover a project."""
    project_id = _project_id(project)
    with _factory() as factory:
        _emit(factory.recover_project(project_id), output_format=output_format)


@app.command("config")
def config(
    output_format: OutputFormat = _FORMAT_JSON_OPTION,
) -> None:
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
        },
        output_format=output_format,
        title="Configuration",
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
