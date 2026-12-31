import os
import uuid
from collections.abc import Iterator
from decimal import Decimal

import pytest
from alembic import command
from alembic.config import Config
from pydantic import SecretStr
from sqlalchemy import Engine, text
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session, sessionmaker

from frontman.core.config import load_settings
from frontman.core.errors import ValidationError
from frontman.db.repositories import (
    ApprovalGateRepository,
    ArtifactRepository,
    ExecutionLogRepository,
    ProjectRepository,
    TaskRepository,
    TokenUsageRepository,
)
from frontman.db.session import (
    DatabaseSessionManager,
    check_db_connection,
    create_db_engine,
    create_session_factory,
    get_db_identity,
    ping_database,
    session_scope,
)


def _normalize_pg_identity(raw_url: str) -> tuple[str, int, str]:
    return get_db_identity(raw_url).as_tuple()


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
        raise RuntimeError("TEST_DATABASE_URL must not target the development database.")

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
def session_factory(db_engine: Engine, migrated_schema: None) -> sessionmaker[Session]:
    return create_session_factory(db_engine)


def test_db_connection(db_engine: Engine) -> None:
    assert check_db_connection(db_engine) is True
    assert ping_database(db_engine) is True


def test_session_manager_wrapper(db_engine: Engine, migrated_schema: None) -> None:
    with DatabaseSessionManager(engine=db_engine) as manager:
        assert manager.ping() is True
        ident = manager.identity()
        assert ident.database != ""
        with manager.session() as session:
            proj = ProjectRepository().create(session, name="mgr_demo", repo_path="/tmp/mgr")
            assert ProjectRepository().get(session, proj.id) is not None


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


def test_extended_core_repositories(session_factory: sessionmaker[Session]) -> None:
    projects = ProjectRepository()
    artifacts = ArtifactRepository()
    tasks = TaskRepository()
    gates = ApprovalGateRepository()
    usage_repo = TokenUsageRepository()

    with session_scope(session_factory) as session:
        proj = projects.create(session, name="extended-core", repo_path="/tmp/ext")
        projects.update_stage(session, proj.id, "planning")
        all_projects = projects.list_all(session)
        assert any(p.id == proj.id and p.lifecycle_stage == "planning" for p in all_projects)

        v1 = artifacts.get_next_version(session, proj.id, "spec")
        assert v1 == 1
        a1 = artifacts.create(session, proj.id, "spec", v1, "spec 1", "sha256:1")
        v2 = artifacts.get_next_version(session, proj.id, "spec")
        assert v2 == 2
        a2 = artifacts.create(session, proj.id, "spec", v2, "spec 2", "sha256:2")
        artifacts.mark_approved(session, a2.id)
        latest = artifacts.get_latest(session, proj.id, "spec")
        assert latest is not None and latest.id == a2.id and latest.is_approved is True
        assert [a.id for a in artifacts.list_for_project(session, proj.id)] == [a1.id, a2.id]

        t1 = tasks.create(session, proj.id, "Task 1", "Desc 1", "AC 1")
        t2 = tasks.create(session, proj.id, "Task 2", "Desc 2", "AC 2")
        tasks.add_dependency(session, t2.id, t1.id)
        with pytest.raises(ValidationError):
            tasks.add_dependency(session, t1.id, t1.id)
        tasks.update_status(session, t1.id, "in_progress", branch_name="frontman/t1")
        tasks.increment_retry(session, t1.id)
        listed = tasks.list_for_project(session, proj.id, status="in_progress")
        assert len(listed) == 1 and listed[0].retry_count == 1

        gate = gates.create(session, proj.id, "spec_arch")
        assert gates.get(session, gate.id) is not None
        assert len(gates.list_pending(session, proj.id)) == 1
        assert len(gates.list_for_project(session, proj.id)) == 1

        usage_repo.record(
            session,
            project_id=proj.id,
            task_id=t1.id,
            agent_role="implementer",
            provider="groq",
            model="llama-3.3-70b-versatile",
            prompt_tokens=100,
            completion_tokens=50,
            status="ok",
            cost_usd=Decimal("0.000150"),
        )
        total_tokens, total_cost = usage_repo.sum_tokens_and_cost(session, proj.id)
        assert total_tokens == 150
        assert total_cost == Decimal("0.000150")
