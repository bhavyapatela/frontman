import ast
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import Engine, UniqueConstraint
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session, sessionmaker
from tests.test_db import resolve_test_database_url

from frontman.core.errors import ConfigurationError, DatabaseError
from frontman.db.base import Base
from frontman.db.models import (
    DeliveryReport,
    SecurityAuditLog,
    TokenBudgetReservation,
    WorkflowCheckpoint,
    WorkflowRun,
)
from frontman.db.repositories import (
    ApprovalGateRepository,
    ArtifactRepository,
    DecisionRepository,
    DeliveryReportRepository,
    ProjectRepository,
    SecurityAuditLogRepository,
    TaskRepository,
    TokenBudgetReservationRepository,
    WorkflowCheckpointRepository,
    WorkflowRunRepository,
)
from frontman.db.session import (
    DatabaseSessionManager,
    check_db_connection,
    create_db_engine,
    create_session_factory,
    ping_database,
    session_scope,
)


def test_extended_tables_registered_in_metadata() -> None:
    expected_tables = {
        "projects",
        "artifacts",
        "decisions",
        "tasks",
        "task_dependencies",
        "approval_gates",
        "execution_logs",
        "token_usage",
        "workflow_runs",
        "workflow_checkpoints",
        "security_audit_logs",
        "delivery_reports",
        "token_budget_reservations",
    }
    assert expected_tables.issubset(set(Base.metadata.tables.keys()))


def test_extended_model_constraints_and_indexes() -> None:
    run_table = WorkflowRun.__table__
    assert {idx.name for idx in run_table.indexes} >= {"ix_workflow_runs_project_status"}
    pending_fk = [fk for fk in run_table.foreign_keys if fk.parent.name == "pending_gate_id"]
    assert len(pending_fk) == 1
    assert pending_fk[0].ondelete == "SET NULL"

    cp_table = WorkflowCheckpoint.__table__
    uq_names = {c.name for c in cp_table.constraints if isinstance(c, UniqueConstraint)}
    assert "uq_workflow_checkpoints_run_step" in uq_names

    audit_table = SecurityAuditLog.__table__
    assert {idx.name for idx in audit_table.indexes} >= {"ix_security_audit_project_created"}

    budget_table = TokenBudgetReservation.__table__
    assert {idx.name for idx in budget_table.indexes} >= {"ix_token_budget_res_project_status"}

    delivery_table = DeliveryReport.__table__
    fk_targets = {fk.column.table.name for fk in delivery_table.foreign_keys}
    assert fk_targets == {"projects", "workflow_runs", "artifacts"}


def test_migration_0002_downgrade_reverse_fk_order() -> None:
    migration_path = (
        Path(__file__).resolve().parent.parent
        / "alembic"
        / "versions"
        / "0002_extended_factory_schema.py"
    )
    source = migration_path.read_text(encoding="utf-8")
    tree = ast.parse(source)

    assignments: dict[str, object] = {}
    for node in tree.body:
        if (
            isinstance(node, ast.AnnAssign)
            and isinstance(node.target, ast.Name)
            and node.value is not None
        ):
            assignments[node.target.id] = ast.literal_eval(node.value)

    assert assignments["revision"] == "0002_extended_factory_schema"
    assert assignments["down_revision"] == "0001_initial_schema"

    downgrade_fn = next(
        node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "downgrade"
    )
    dropped_tables: list[str] = []
    for stmt in ast.walk(downgrade_fn):
        if (
            isinstance(stmt, ast.Call)
            and isinstance(stmt.func, ast.Attribute)
            and stmt.func.attr == "drop_table"
            and stmt.args
            and isinstance(stmt.args[0], ast.Constant)
            and isinstance(stmt.args[0].value, str)
        ):
            dropped_tables.append(stmt.args[0].value)

    assert dropped_tables == [
        "delivery_reports",
        "workflow_checkpoints",
        "token_budget_reservations",
        "security_audit_logs",
        "workflow_runs",
    ]


def test_session_manager_validation_and_ping_failure() -> None:
    with pytest.raises(ConfigurationError):
        DatabaseSessionManager()

    failing_engine = MagicMock(spec=Engine)
    failing_engine.connect.side_effect = OperationalError("SELECT 1", {}, Exception("down"))
    assert ping_database(failing_engine) is False


@pytest.fixture(scope="module")
def ext_db_engine() -> Iterator[Engine]:
    try:
        test_url = resolve_test_database_url()
    except RuntimeError as exc:
        pytest.fail(str(exc))
    engine = create_db_engine(test_url)
    try:
        check_db_connection(engine)
    except OperationalError:
        pytest.skip("PostgreSQL is not reachable from this environment")
    yield engine
    engine.dispose()


@pytest.fixture(scope="module")
def ext_migrated_schema(ext_db_engine: Engine) -> Iterator[None]:
    cfg = Config("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", resolve_test_database_url().get_secret_value())
    command.upgrade(cfg, "head")
    yield
    command.downgrade(cfg, "base")
    command.upgrade(cfg, "head")


@pytest.fixture()
def ext_session_factory(ext_db_engine: Engine, ext_migrated_schema: None) -> sessionmaker[Session]:
    return create_session_factory(ext_db_engine)


def test_repository_missing_record_errors() -> None:
    mock_session = MagicMock(spec=Session)
    mock_session.get.return_value = None
    missing_id = uuid.uuid4()

    with pytest.raises(DatabaseError) as exc_proj:
        ProjectRepository().update_stage(mock_session, missing_id, "planning")
    assert exc_proj.value.code == "PROJECT_NOT_FOUND"

    with pytest.raises(DatabaseError) as exc_art:
        ArtifactRepository().mark_approved(mock_session, missing_id)
    assert exc_art.value.code == "ARTIFACT_NOT_FOUND"

    with pytest.raises(DatabaseError) as exc_run:
        WorkflowRunRepository().update_state(mock_session, missing_id, status="failed")
    assert exc_run.value.code == "WORKFLOW_RUN_NOT_FOUND"

    with pytest.raises(DatabaseError) as exc_report:
        DeliveryReportRepository().mark_approved(mock_session, missing_id)
    assert exc_report.value.code == "DELIVERY_REPORT_NOT_FOUND"

    with pytest.raises(DatabaseError) as exc_budget:
        TokenBudgetReservationRepository().reconcile(mock_session, missing_id, 100)
    assert exc_budget.value.code == "BUDGET_RESERVATION_NOT_FOUND"

    with pytest.raises(DatabaseError) as exc_rel:
        TokenBudgetReservationRepository().release(mock_session, missing_id)
    assert exc_rel.value.code == "BUDGET_RESERVATION_NOT_FOUND"


def test_decision_and_security_audit_repositories(
    ext_session_factory: sessionmaker[Session],
) -> None:
    projects = ProjectRepository()
    tasks = TaskRepository()
    decisions = DecisionRepository()
    audits = SecurityAuditLogRepository()

    with session_scope(ext_session_factory) as session:
        proj = projects.create(session, name="audit-proj", repo_path="/tmp/audit")
        task = tasks.create(session, proj.id, "Secure Task", "Desc", "AC")

        dec = decisions.create(
            session,
            project_id=proj.id,
            title="Use PostgreSQL",
            decision="PostgreSQL 16",
            rationale="ACID + SKIP LOCKED",
        )
        assert decisions.get(session, dec.id) is not None
        assert len(decisions.list_for_project(session, proj.id)) == 1

        audits.record(
            session,
            project_id=proj.id,
            task_id=task.id,
            event_type="command_policy",
            severity="high",
            actor="safety_policy",
            decision="deny",
            reason="Blocked shell chaining",
            details={"command": "pytest && rm -rf /"},
        )
        audits.record(
            session,
            project_id=proj.id,
            event_type="gate_created",
            severity="info",
            actor="approval_manager",
            decision="pending",
            reason="Waiting human review",
        )

        high_only = audits.list_for_project(session, proj.id, severity="high")
        assert len(high_only) == 1
        assert high_only[0].actor == "safety_policy"
        assert len(audits.list_for_project(session, proj.id, limit=1)) == 1


def test_workflow_run_and_checkpoint_repositories(
    ext_session_factory: sessionmaker[Session],
) -> None:
    projects = ProjectRepository()
    gates = ApprovalGateRepository()
    runs = WorkflowRunRepository()
    checkpoints = WorkflowCheckpointRepository()

    with session_scope(ext_session_factory) as session:
        proj = projects.create(session, name="wf-proj", repo_path="/tmp/wf")
        gate = gates.create(session, proj.id, "spec_arch")
        run = runs.create(
            session,
            project_id=proj.id,
            raw_idea="Build a Todo API",
            current_stage="planning",
            status="waiting_approval",
            pending_gate_id=gate.id,
        )
        assert runs.get(session, run.id) is not None
        assert runs.get_latest_for_project(session, proj.id) is not None
        assert len(runs.list_for_project(session, proj.id)) == 1

        runs.update_state(
            session,
            run.id,
            current_stage="task_planning",
            status="running",
            clear_pending_gate=True,
            last_error="transient",
        )
        assert run.pending_gate_id is None
        runs.update_state(
            session,
            run.id,
            status="completed",
            clear_last_error=True,
            completed_at=datetime.now(UTC),
        )
        assert run.last_error is None and run.completed_at is not None

        step0 = checkpoints.get_next_step_index(session, run.id)
        assert step0 == 0
        cp0 = checkpoints.create(
            session,
            run_id=run.id,
            project_id=proj.id,
            step_index=step0,
            stage="planning",
            state_payload={"stage": "planning"},
            checksum="sha256:cp0",
        )
        assert checkpoints.get(session, cp0.id) is not None
        step1 = checkpoints.get_next_step_index(session, run.id)
        assert step1 == 1
        checkpoints.create(
            session,
            run_id=run.id,
            project_id=proj.id,
            step_index=step1,
            stage="completed",
            state_payload={"stage": "completed"},
            checksum="sha256:cp1",
        )
        latest = checkpoints.get_latest_for_run(session, run.id)
        assert latest is not None and latest.step_index == 1
        assert checkpoints.get_latest_for_project(session, proj.id) is not None
        assert len(checkpoints.list_for_run(session, run.id)) == 2

    with pytest.raises(IntegrityError):
        with session_scope(ext_session_factory) as session:
            checkpoints.create(
                session,
                run_id=run.id,
                project_id=proj.id,
                step_index=0,
                stage="dup",
                state_payload={},
                checksum="sha256:dup",
            )


def test_delivery_report_and_budget_reservation_repositories(
    ext_session_factory: sessionmaker[Session],
) -> None:
    projects = ProjectRepository()
    artifacts = ArtifactRepository()
    runs = WorkflowRunRepository()
    reports = DeliveryReportRepository()
    reservations = TokenBudgetReservationRepository()

    with session_scope(ext_session_factory) as session:
        proj = projects.create(session, name="deliv-proj", repo_path="/tmp/deliv")
        run = runs.create(session, proj.id, raw_idea="Ship service")
        art = artifacts.create(
            session,
            project_id=proj.id,
            artifact_type="delivery_report",
            version=1,
            content="{}",
            checksum="sha256:art",
        )
        report = reports.create(
            session,
            project_id=proj.id,
            run_id=run.id,
            artifact_id=art.id,
            summary="Delivered 2/2 tasks",
            total_tasks=2,
            completed_tasks=2,
            total_tokens=1500,
            estimated_cost_usd=Decimal("0.002500"),
            report_payload={"tasks": 2},
            checksum="sha256:rep",
        )
        assert reports.get(session, report.id) is not None
        reports.mark_approved(session, report.id)
        latest = reports.get_latest_for_project(session, proj.id)
        assert latest is not None and latest.approved_at is not None
        assert len(reports.list_for_project(session, proj.id)) == 1

        r1 = reservations.create(session, proj.id, estimated_tokens=500)
        r2 = reservations.create(session, proj.id, estimated_tokens=300)
        assert reservations.get(session, r1.id) is not None
        assert len(reservations.list_active_for_project(session, proj.id)) == 2
        assert reservations.sum_reserved_tokens(session, proj.id) == 800

        reservations.reconcile(session, r1.id, actual_tokens=420)
        assert r1.status == "reconciled" and r1.actual_tokens == 420
        assert reservations.sum_reserved_tokens(session, proj.id) == 300

        reservations.release(session, r2.id)
        assert r2.status == "released"
        assert reservations.sum_reserved_tokens(session, proj.id) == 0
