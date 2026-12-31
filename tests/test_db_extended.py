import ast
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from sqlalchemy import Engine, UniqueConstraint
from sqlalchemy.exc import OperationalError

from frontman.core.errors import ConfigurationError
from frontman.db.base import Base
from frontman.db.models import (
    DeliveryReport,
    SecurityAuditLog,
    TokenBudgetReservation,
    WorkflowCheckpoint,
    WorkflowRun,
)
from frontman.db.session import DatabaseSessionManager, ping_database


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
