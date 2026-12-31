import json
import uuid
from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace

from pydantic import BaseModel, SecretStr

from frontman.cli.rendering import (
    DoctorCheckItem,
    DoctorReport,
    OutputFormat,
    render_doctor_report,
    render_error,
    render_output,
    sanitize_payload,
    sanitize_text,
)
from frontman.core.errors import DatabaseError
from frontman.core.logging import REDACTED_MARKER


class _DemoModel(BaseModel):
    id: uuid.UUID
    name: str
    api_key: SecretStr
    cost: Decimal
    created_at: datetime


def test_sanitize_text_and_payload_redact_secrets() -> None:
    raw = "postgresql://user:supersecret@localhost:5432/frontman gsk_abc123 Bearer tok_999"
    cleaned = sanitize_text(raw)
    assert "supersecret" not in cleaned
    assert "gsk_abc123" not in cleaned
    assert "tok_999" not in cleaned
    assert REDACTED_MARKER in cleaned

    model = _DemoModel(
        id=uuid.UUID("00000000-0000-0000-0000-000000000001"),
        name="demo",
        api_key=SecretStr("secret-value"),
        cost=Decimal("0.012500"),
        created_at=datetime(2026, 1, 1, tzinfo=UTC),
    )
    payload = sanitize_payload(model)
    assert payload["api_key"] == REDACTED_MARKER
    assert payload["cost"] == "0.012500"
    assert payload["id"] == "00000000-0000-0000-0000-000000000001"

    nested = sanitize_payload(
        SimpleNamespace(
            password="hidden",
            database_url="postgresql://admin:dbpass@db:5432/app",
            items=[{"groq_api_key": "gsk_xyz", "ok": True}],
        )
    )
    assert nested["password"] == REDACTED_MARKER
    assert "dbpass" not in nested["database_url"]
    assert nested["items"][0]["groq_api_key"] == REDACTED_MARKER
    assert nested["items"][0]["ok"] is True


def test_render_error_handles_frontman_and_generic_errors() -> None:
    err = DatabaseError(
        "Failed connecting to postgresql://user:secret@host/db",
        code="DB_CONN_FAILED",
        context={"api_key": "gsk_secret", "attempt": 2},
    )
    text_out = render_error(err, as_json=False)
    assert text_out.startswith("Error [DB_CONN_FAILED]:")
    assert "secret" not in text_out

    json_out = json.loads(render_error(err, as_json=True))
    assert json_out["error"] is True
    assert json_out["code"] == "DB_CONN_FAILED"
    assert json_out["context"]["api_key"] == REDACTED_MARKER
    assert "secret" not in json_out["message"]

    generic_json = json.loads(render_error(RuntimeError("Bearer topsecret"), as_json=True))
    assert generic_json["code"] == "CLI_ERROR"
    assert "topsecret" not in generic_json["message"]


def test_render_doctor_report_text_and_json() -> None:
    report = DoctorReport(
        overall_ok=True,
        checks=[
            DoctorCheckItem(name="Configuration", status="ok", ok=True),
            DoctorCheckItem(name="Database", status="ok", ok=True),
        ],
    )
    text_out = render_doctor_report(report, as_json=False)
    assert text_out == "Configuration: OK\nDatabase: OK"

    failing = DoctorReport(
        overall_ok=False,
        checks=[
            DoctorCheckItem(name="Configuration", status="ok", ok=True),
            DoctorCheckItem(
                name="Database",
                status="unavailable",
                ok=False,
                detail="postgresql://u:pw@localhost/db",
            ),
        ],
    )
    failing_text = render_doctor_report(failing, as_json=False)
    assert "Database: unavailable" in failing_text
    assert "pw" not in failing_text

    failing_json = json.loads(render_doctor_report(failing, as_json=True))
    assert failing_json["overall_ok"] is False
    assert "pw" not in failing_json["checks"][1]["detail"]


def test_render_output_formats_domain_payloads_in_text_and_json() -> None:
    projects = [
        {
            "id": "00000000-0000-0000-0000-000000000001",
            "name": "todo-api",
            "repo_path": "/tmp/todo",
            "lifecycle_stage": "planning",
            "token_budget": 100000,
        }
    ]
    assert "Projects (1):" in render_output(projects, output_format=OutputFormat.TEXT)
    parsed_projects = json.loads(render_output(projects, output_format=OutputFormat.JSON))
    assert parsed_projects[0]["name"] == "todo-api"

    tasks = [
        {
            "id": "00000000-0000-0000-0000-000000000010",
            "title": "Add routes",
            "status": "completed",
            "branch_name": "frontman/task-1",
            "retry_count": 0,
        }
    ]
    tasks_text = render_output(tasks, output_format=OutputFormat.TEXT)
    assert "Tasks (1):" in tasks_text
    assert "[completed]" in tasks_text

    artifacts = [
        {
            "id": "00000000-0000-0000-0000-000000000020",
            "type": "spec",
            "version": 2,
            "checksum": "sha256:abcdef1234567890",
            "is_approved": True,
            "integrity_valid": True,
        }
    ]
    artifacts_text = render_output(artifacts, output_format=OutputFormat.TEXT)
    assert "Artifacts (1):" in artifacts_text
    assert "integrity=valid" in artifacts_text

    detail = {
        "id": "00000000-0000-0000-0000-000000000020",
        "project_id": "00000000-0000-0000-0000-000000000001",
        "type": "spec",
        "version": 2,
        "checksum": "sha256:abcdef",
        "is_approved": True,
        "integrity_valid": True,
        "created_at": "2026-01-01T00:00:00Z",
        "content": "Spec body with token gsk_secret_should_redact",
    }
    detail_text = render_output(detail, output_format=OutputFormat.TEXT)
    assert "--- Content ---" in detail_text
    assert "gsk_secret_should_redact" not in detail_text

    checkpoints = [
        {
            "id": "00000000-0000-0000-0000-000000000030",
            "run_id": "00000000-0000-0000-0000-000000000031",
            "project_id": "00000000-0000-0000-0000-000000000001",
            "step_index": 3,
            "stage": "gate_spec_arch",
            "checksum": "sha256:11223344",
            "created_at": "2026-01-01T00:00:00Z",
        }
    ]
    cp_text = render_output(checkpoints, output_format=OutputFormat.TEXT)
    assert "Checkpoints (1):" in cp_text
    assert "step=3" in cp_text
    assert "gate_spec_arch" in cp_text

    verification = [
        {
            "artifact_id": "00000000-0000-0000-0000-000000000040",
            "version": 1,
            "checksum": "sha256:9999",
            "integrity_valid": True,
            "decision": "PASS",
            "summary": "pytest=passed",
            "checks": [{"name": "pytest", "status": "passed", "returncode": 0}],
            "missing_capabilities": [],
            "created_at": "2026-01-01T00:00:00Z",
        }
    ]
    ver_text = render_output(verification, output_format=OutputFormat.TEXT)
    assert "Verification Evidence (1):" in ver_text
    assert "decision=PASS" in ver_text
    assert "pytest: passed (rc=0)" in ver_text

    task_diff = {
        "task_id": "00000000-0000-0000-0000-000000000010",
        "project_id": "00000000-0000-0000-0000-000000000001",
        "branch_name": "frontman/task-1",
        "worktree_path": "/tmp/wt",
        "base_branch": "frontman/integration",
        "changed_files": ["src/app.py"],
        "diff_stat": " src/app.py | 5 +++++",
        "patch": "+def hello():\n+    return 'world'",
        "truncated": True,
    }
    diff_text = render_output(task_diff, output_format=OutputFormat.TEXT)
    assert "Task Diff:" in diff_text
    assert "src/app.py" in diff_text
    assert "[Patch output truncated]" in diff_text

    delivery = {
        "project_id": "00000000-0000-0000-0000-000000000001",
        "delivered": True,
        "delivery_report_id": "00000000-0000-0000-0000-000000000050",
        "artifact_id": "00000000-0000-0000-0000-000000000051",
        "summary": "Delivered cleanly",
        "total_tasks": 2,
        "completed_tasks": 2,
        "total_tokens": 100,
        "estimated_cost_usd": "0.0001",
    }
    delivery_text = render_output(delivery, output_format=OutputFormat.TEXT)
    assert "Delivery: DELIVERED" in delivery_text
    assert "Delivered cleanly" in delivery_text

    assert render_output([], output_format=OutputFormat.TEXT, title="Tasks") == "Tasks: (none)"
