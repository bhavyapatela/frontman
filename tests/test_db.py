import os
import uuid
from collections.abc import Iterator

import pytest
from alembic import command
from alembic.config import Config
from pydantic import SecretStr
from sqlalchemy import Engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session, sessionmaker

from frontman.core.config import load_settings
from frontman.db.repositories import (
    ArtifactRepository,
    ExecutionLogRepository,
    ProjectRepository,
    TaskRepository,
)
from frontman.db.session import (
    check_db_connection,
    create_db_engine,
    create_session_factory,
    session_scope,
)


def _normalize_pg_identity(raw_url: str) -> tuple[str, int, str]:
    parsed = make_url(raw_url)
    host = (parsed.host or "localhost").lower()
    port = parsed.port or 5432
    database = parsed.database or ""
    return (host, port, database)


def resolve_test_database_url() -> SecretStr:
    test_url_raw = os.environ.get("TEST_DATABASE_URL")
    if not test_url_raw:
        raise RuntimeError(
            "TEST_DATABASE_URL is required for PostgreSQL integration tests. "
            "Set TEST_DATABASE_URL to an isolated disposable database."
        )

    try:
        dev_url_raw = load_settings().database_url.get_secret_value()
    except Exception as exc:
        raise RuntimeError(
            "Cannot verify development database identity; refusing to run integration tests."
        ) from exc

    if _normalize_pg_identity(test_url_raw) == _normalize_pg_identity(dev_url_raw):
        raise RuntimeError(
            "TEST_DATABASE_URL must not target the development database."
        )

    return SecretStr(test_url_raw)


def _get_test_db_url() -> SecretStr:
    try:
        return resolve_test_database_url()
    except RuntimeError as exc:
        pytest.fail(str(exc))


@pytest.fixture(scope="module")
def db_engine() -> Iterator[Engine]:
    engine = create_db_engine(_get_test_db_url())
    try:
        check_db_connection(engine)
    except OperationalError:
        pytest.skip("PostgreSQL is not reachable from this environment")
    yield engine
    engine.dispose()


@pytest.fixture(scope="module")
def migrated_schema(db_engine: Engine) -> Iterator[None]:
    cfg = Config("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", _get_test_db_url().get_secret_value())
    command.upgrade(cfg, "head")
    yield
    command.downgrade(cfg, "base")
    command.upgrade(cfg, "head")


@pytest.fixture()
def session_factory(
    db_engine: Engine, migrated_schema: None
) -> sessionmaker[Session]:
    return create_session_factory(db_engine)


def test_db_connection(db_engine: Engine) -> None:
    assert check_db_connection(db_engine) is True


def test_project_artifact_unique_and_fk(session_factory: sessionmaker[Session]) -> None:
    projects = ProjectRepository()
    artifacts = ArtifactRepository()

    with session_scope(session_factory) as session:
        proj = projects.create(session, name="demo", repo_path="/tmp/demo")
        artifacts.create(
            session,
            project_id=proj.id,
            artifact_type="spec",
            version=1,
            content="spec v1",
            checksum="abc",
        )

    with pytest.raises(IntegrityError):
        with session_scope(session_factory) as session:
            artifacts.create(
                session,
                project_id=proj.id,
                artifact_type="spec",
                version=1,
                content="dup",
                checksum="def",
            )

    with pytest.raises(IntegrityError):
        with session_scope(session_factory) as session:
            artifacts.create(
                session,
                project_id=uuid.uuid4(),
                artifact_type="spec",
                version=1,
                content="orphan",
                checksum="ghi",
            )


def test_task_dependencies_and_jsonb_logs(session_factory: sessionmaker[Session]) -> None:
    projects = ProjectRepository()
    tasks = TaskRepository()
    logs = ExecutionLogRepository()

    with session_scope(session_factory) as session:
        proj = projects.create(session, name="deps", repo_path="/tmp/deps")
        t1 = tasks.create(session, proj.id, "t1", "d1", "ac1")
        t2 = tasks.create(session, proj.id, "t2", "d2", "ac2")
        t2.dependencies.append(t1)
        logs.append(
            session,
            project_id=proj.id,
            task_id=t2.id,
            agent_role="planner",
            action="plan_created",
            status="ok",
            details={"count": 2},
        )
        entries = logs.list_for_project(session, proj.id)
        assert len(entries) == 1
        assert entries[0].details == {"count": 2}
        assert len(t2.dependencies) == 1


def test_transaction_rollback(session_factory: sessionmaker[Session]) -> None:
    projects = ProjectRepository()
    with pytest.raises(RuntimeError):
        with session_scope(session_factory) as session:
            projects.create(session, name="rolled_back", repo_path="/tmp/rb")
            raise RuntimeError("force rollback")

    with session_factory() as session:
        count = session.execute(
            text("SELECT count(*) FROM projects WHERE name = 'rolled_back'")
        ).scalar_one()
        assert count == 0
