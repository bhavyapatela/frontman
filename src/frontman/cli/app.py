import uuid

import typer

from frontman import __version__
from frontman.core.config import load_settings
from frontman.db.repositories import ProjectRepository
from frontman.db.session import (
    check_db_connection,
    create_db_engine,
    create_session_factory,
    session_scope,
)
from frontman.orchestrator.approvals import ApprovalManager

app = typer.Typer(
    name="frontman",
    help="FRONTMAN: AI-powered software engineering orchestration system.",
    no_args_is_help=True,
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


@app.command()
def doctor() -> None:
    """Verify configuration and database connectivity without exposing secrets."""
    settings = load_settings()
    engine = create_db_engine(settings.database_url)
    try:
        check_db_connection(engine)
        typer.echo("Configuration: OK\nDatabase: OK")
    finally:
        engine.dispose()


@app.command()
def init(
    name: str = typer.Argument(..., help="Project name"),
    repo_path: str = typer.Option(".", "--repo", help="Path to target Git repository"),
    token_budget: int = typer.Option(100000, "--budget", help="Project token budget"),
) -> None:
    """Initialize a new FRONTMAN project in PostgreSQL."""
    settings = load_settings()
    engine = create_db_engine(settings.database_url)
    try:
        factory = create_session_factory(engine)
        with session_scope(factory) as session:
            project = ProjectRepository().create(
                session, name=name, repo_path=repo_path, token_budget=token_budget
            )
            typer.echo(f"Initialized project {project.name} ({project.id})")
    finally:
        engine.dispose()


@app.command()
def approve(
    gate_id: str = typer.Argument(..., help="Approval gate UUID"),
    reject: bool = typer.Option(False, "--reject", help="Reject instead of approve"),
    feedback: str | None = typer.Option(None, "--feedback", help="Optional feedback"),
) -> None:
    """Approve or reject a pending human approval gate."""
    settings = load_settings()
    engine = create_db_engine(settings.database_url)
    try:
        factory = create_session_factory(engine)
        with session_scope(factory) as session:
            gate = ApprovalManager().resolve_gate(
                session,
                gate_id=uuid.UUID(gate_id),
                approved=not reject,
                feedback=feedback,
            )
            typer.echo(f"Gate {gate.id} -> {gate.status}")
    finally:
        engine.dispose()
