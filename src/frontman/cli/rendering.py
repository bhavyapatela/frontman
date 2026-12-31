import json
import uuid
from collections.abc import Mapping, Sequence
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from pydantic import BaseModel, Field

from frontman.core.errors import FrontmanError
from frontman.core.logging import REDACTED_MARKER, redact_secrets, redact_value

_SENSITIVE_FIELD_NAMES = frozenset(
    {
        "api_key",
        "groq_api_key",
        "password",
        "secret",
        "secret_key",
        "private_key",
        "access_token",
        "refresh_token",
        "auth_token",
        "bearer_token",
        "credentials",
    }
)


class OutputFormat(StrEnum):
    JSON = "json"
    TEXT = "text"


class DoctorCheckItem(BaseModel):
    name: str
    status: str
    ok: bool
    detail: str = ""


class DoctorReport(BaseModel):
    overall_ok: bool
    checks: list[DoctorCheckItem] = Field(default_factory=list)


def sanitize_text(text: str) -> str:
    """Scrub secrets, URL credentials, and SecretStr markers from CLI output."""
    return redact_secrets(text)


def sanitize_payload(value: Any) -> Any:
    """Recursively convert models/primitives into secret-redacted JSON-ready data."""
    if isinstance(value, BaseModel):
        return sanitize_payload(value.model_dump(mode="json"))
    if isinstance(value, SimpleNamespace):
        return sanitize_payload(vars(value))
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, Path):
        return sanitize_text(str(value))
    if isinstance(value, Mapping):
        sanitized: dict[str, Any] = {}
        for key, item in value.items():
            key_str = str(key)
            if key_str.lower() in _SENSITIVE_FIELD_NAMES:
                sanitized[key_str] = REDACTED_MARKER
            else:
                sanitized[key_str] = sanitize_payload(item)
        return sanitized
    if isinstance(value, (list, tuple, set, frozenset)):
        return [sanitize_payload(item) for item in value]
    return redact_value(value)


def _to_json(data: Any) -> str:
    return json.dumps(sanitize_payload(data), indent=2, sort_keys=True, default=str)


def _short_id(value: object) -> str:
    text = str(value)
    return text[:8] if len(text) > 8 else text


def _format_integrity(value: Any) -> str:
    if value is True:
        return "valid"
    if value is False:
        return "INVALID"
    return "unchecked"


def render_error(
    error: BaseException | str,
    *,
    as_json: bool = False,
) -> str:
    """Format an error safely without leaking credentials or SecretStr payloads."""
    if isinstance(error, FrontmanError):
        payload: dict[str, Any] = {
            "error": True,
            "error_type": type(error).__name__,
            "code": error.code,
            "message": sanitize_text(error.message),
            "recoverable": error.recoverable,
            "context": sanitize_payload(error.context),
        }
        if as_json:
            return _to_json(payload)
        return f"Error [{payload['code']}]: {payload['message']}"

    message = sanitize_text(str(error))
    if as_json:
        return _to_json(
            {
                "error": True,
                "error_type": type(error).__name__ if isinstance(error, BaseException) else "Error",
                "code": "CLI_ERROR",
                "message": message,
            }
        )
    return f"Error: {message}"


def render_doctor_report(report: DoctorReport, *, as_json: bool = False) -> str:
    """Render environment, configuration, DB, and tool checks."""
    if as_json:
        return _to_json(report)

    lines: list[str] = []
    for check in report.checks:
        marker = "OK" if check.ok else sanitize_text(check.status)
        detail = sanitize_text(check.detail)
        if detail:
            lines.append(f"{sanitize_text(check.name)}: {marker} ({detail})")
        else:
            lines.append(f"{sanitize_text(check.name)}: {marker}")
    return "\n".join(lines)


def _render_kv(key: str, value: Any, *, indent: int = 0) -> list[str]:
    prefix = " " * indent
    label = key.replace("_", " ").capitalize()
    if isinstance(value, Mapping):
        if not value:
            return [f"{prefix}{label}: {{}}"]
        lines = [f"{prefix}{label}:"]
        for sub_key, sub_val in value.items():
            lines.extend(_render_kv(str(sub_key), sub_val, indent=indent + 2))
        return lines
    if isinstance(value, list):
        if not value:
            return [f"{prefix}{label}: []"]
        lines = [f"{prefix}{label}:"]
        for item in value:
            if isinstance(item, Mapping):
                summary = ", ".join(f"{k}={v}" for k, v in item.items())
                lines.append(f"{prefix}  - {sanitize_text(summary)}")
            else:
                lines.append(f"{prefix}  - {sanitize_text(str(item))}")
        return lines
    return [f"{prefix}{label}: {sanitize_text(str(value))}"]


def _render_projects_text(items: Sequence[Mapping[str, Any]]) -> str:
    lines = [f"Projects ({len(items)}):"]
    for item in items:
        lines.append(
            f"- {_short_id(item.get('id', ''))}  {item.get('name', '')}  "
            f"stage={item.get('lifecycle_stage', '')}  budget={item.get('token_budget', '')}  "
            f"repo={item.get('repo_path', '')}"
        )
    return "\n".join(lines)


def _render_tasks_text(items: Sequence[Mapping[str, Any]]) -> str:
    lines = [f"Tasks ({len(items)}):"]
    for item in items:
        branch = item.get("branch_name") or "-"
        retries = item.get("retry_count", 0)
        lines.append(
            f"- {_short_id(item.get('id', ''))}  [{item.get('status', '')}]  "
            f"{item.get('title', '')}  branch={branch}  retries={retries}"
        )
    return "\n".join(lines)


def _render_artifacts_text(items: Sequence[Mapping[str, Any]]) -> str:
    lines = [f"Artifacts ({len(items)}):"]
    for item in items:
        integrity = _format_integrity(item.get("integrity_valid"))
        approved = "yes" if item.get("is_approved") else "no"
        checksum = str(item.get("checksum", ""))[:16]
        lines.append(
            f"- {_short_id(item.get('id', ''))}  {item.get('type', '')} "
            f"v{item.get('version', '')}  approved={approved}  "
            f"integrity={integrity}  checksum={checksum}"
        )
    return "\n".join(lines)


def _render_checkpoints_text(items: Sequence[Mapping[str, Any]]) -> str:
    lines = [f"Checkpoints ({len(items)}):"]
    for item in items:
        checksum = str(item.get("checksum", ""))[:16]
        lines.append(
            f"- step={item.get('step_index', '')}  stage={item.get('stage', '')}  "
            f"run={_short_id(item.get('run_id', ''))}  checksum={checksum}  "
            f"at={item.get('created_at', '')}"
        )
    return "\n".join(lines)


def _render_verification_text(items: Sequence[Mapping[str, Any]]) -> str:
    lines = [f"Verification Evidence ({len(items)}):"]
    for item in items:
        integrity = _format_integrity(item.get("integrity_valid"))
        lines.append(
            f"- Artifact {_short_id(item.get('artifact_id', ''))} "
            f"(v{item.get('version', '')}): decision={item.get('decision', '')}  "
            f"integrity={integrity}"
        )
        summary = item.get("summary")
        if summary:
            lines.append(f"  Summary: {summary}")
        checks = item.get("checks") or []
        if isinstance(checks, Sequence) and not isinstance(checks, (str, bytes)):
            for check in checks:
                if isinstance(check, Mapping):
                    rc = check.get("returncode")
                    rc_part = f" (rc={rc})" if rc is not None else ""
                    name = check.get("name", "check")
                    status = check.get("status", "")
                    lines.append(f"    * {name}: {status}{rc_part}")
                else:
                    lines.append(f"    * {check}")
        missing = item.get("missing_capabilities") or []
        if missing:
            lines.append(f"  Missing capabilities: {', '.join(str(m) for m in missing)}")
    return "\n".join(lines)


def _render_logs_text(items: Sequence[Mapping[str, Any]]) -> str:
    lines = [f"Logs ({len(items)}):"]
    for item in items:
        sev = f" severity={item['severity']}" if item.get("severity") else ""
        lines.append(
            f"- {item.get('created_at', '')}  [{item.get('category', '')}]  "
            f"{item.get('actor', '')}  {item.get('action_or_event', '')} -> "
            f"{item.get('status_or_decision', '')}{sev}"
        )
    return "\n".join(lines)


def _render_gates_text(items: Sequence[Mapping[str, Any]]) -> str:
    lines = [f"Approval Gates ({len(items)}):"]
    for item in items:
        feedback = item.get("feedback") or "-"
        lines.append(
            f"- {_short_id(item.get('id', ''))}  {item.get('gate_type', '')}  "
            f"status={item.get('status', '')}  feedback={feedback}"
        )
    return "\n".join(lines)


def _render_inspection_text(data: Mapping[str, Any]) -> str:
    project = data.get("project")
    proj_map = project if isinstance(project, Mapping) else {}
    lines = [
        f"Project: {proj_map.get('name', '')} ({proj_map.get('id', '')})",
        f"Repository: {proj_map.get('repo_path', '')}",
        f"Run ID: {data.get('run_id') or '-'}",
        f"Current Stage: {data.get('current_stage', '')}",
        f"Run Status: {data.get('run_status') or '-'}",
        f"Pending Gates: {len(data.get('pending_gates') or [])}",
        f"Tasks: {data.get('completed_tasks', 0)}/{data.get('total_tasks', 0)} completed",
        f"Artifacts: {len(data.get('artifacts') or [])}",
        f"Token Usage: {data.get('total_tokens', 0)} (cost={data.get('cost_usd', '0')})",
    ]
    if data.get("last_error"):
        lines.append(f"Last Error: {data['last_error']}")
    pending_gates = data.get("pending_gates") or []
    if pending_gates:
        lines.append("")
        lines.append(_render_gates_text(pending_gates))
    artifacts = data.get("artifacts") or []
    if artifacts:
        lines.append("")
        lines.append(_render_artifacts_text(artifacts))
    return "\n".join(lines)


def _render_artifact_detail_text(data: Mapping[str, Any]) -> str:
    lines = [
        f"Artifact: {data.get('id', '')}",
        f"Project: {data.get('project_id', '')}",
        f"Type: {data.get('type', '')} (v{data.get('version', '')})",
        f"Approved: {'yes' if data.get('is_approved') else 'no'}",
        f"Integrity: {_format_integrity(data.get('integrity_valid'))}",
        f"Checksum: {data.get('checksum', '')}",
        f"Created: {data.get('created_at', '')}",
        "--- Content ---",
        str(data.get("content", "")),
    ]
    return "\n".join(lines)


def _render_task_diff_text(data: Mapping[str, Any]) -> str:
    changed = data.get("changed_files") or []
    lines = [
        f"Task Diff: {data.get('task_id', '')}",
        f"Project: {data.get('project_id', '')}",
        f"Branch: {data.get('branch_name', '')} -> {data.get('base_branch', '')}",
        f"Worktree: {data.get('worktree_path', '')}",
        f"Changed Files ({len(changed)}):",
    ]
    for path in changed:
        lines.append(f"  - {path}")
    if data.get("diff_stat"):
        lines.append("--- Diff Stat ---")
        lines.append(str(data["diff_stat"]).rstrip())
    if data.get("patch"):
        lines.append("--- Patch ---")
        lines.append(str(data["patch"]).rstrip())
    if data.get("truncated"):
        lines.append("[Patch output truncated]")
    return "\n".join(lines)


def _render_recovery_text(data: Mapping[str, Any]) -> str:
    lines = [
        f"Recovery Plan: project={data.get('project_id', '')}",
        f"Run ID: {data.get('run_id') or '-'}",
        f"Checkpoint Verified: {'yes' if data.get('checkpoint_verified') else 'no'}",
        f"Checkpoint Stage: {data.get('checkpoint_stage') or '-'}",
        f"Resume Stage: {data.get('resume_stage', '')}",
    ]
    if data.get("summary"):
        lines.append(f"Summary: {data['summary']}")
    actions = data.get("actions") or []
    if actions:
        lines.append(f"Actions ({len(actions)}):")
        for action in actions:
            if isinstance(action, Mapping):
                lines.append(
                    f"  - {_short_id(action.get('task_id', ''))}: "
                    f"{action.get('previous_status', '')} -> {action.get('new_status', '')} "
                    f"({action.get('reason', '')})"
                )
    return "\n".join(lines)


def _render_delivery_text(data: Mapping[str, Any]) -> str:
    cost = data.get("estimated_cost_usd", "0")
    lines = [
        f"Delivery: {'DELIVERED' if data.get('delivered') else 'NOT DELIVERED'}",
        f"Project: {data.get('project_id', '')}",
        f"Delivery Report ID: {data.get('delivery_report_id') or '-'}",
        f"Artifact ID: {data.get('artifact_id') or '-'}",
        f"Tasks: {data.get('completed_tasks', 0)}/{data.get('total_tasks', 0)} completed",
        f"Tokens: {data.get('total_tokens', 0)} (estimated cost={cost})",
        f"Summary: {data.get('summary', '')}",
    ]
    integ = data.get("integration_result")
    if isinstance(integ, Mapping):
        lines.append(
            f"Integration: merged={'yes' if integ.get('merged') else 'no'} "
            f"commit={integ.get('commit_sha') or '-'}"
        )
    return "\n".join(lines)


def _render_overview_text(data: Mapping[str, Any]) -> str:
    totals = data.get("totals")
    totals_map = totals if isinstance(totals, Mapping) else {}
    total_projects = totals_map.get("projects", 0)
    active_projects = totals_map.get("active_projects", 0)
    completed_tasks = totals_map.get("completed_tasks", 0)
    failed_tasks = totals_map.get("failed_tasks", 0)
    lines = [
        "FRONTMAN Overview:",
        f"  Projects: {total_projects} ({active_projects} active)",
        f"  Running Workflows: {totals_map.get('running_workflows', 0)}",
        f"  Pending Approvals: {totals_map.get('pending_approvals', 0)}",
        f"  Tasks: {completed_tasks} completed, {failed_tasks} failed",
        f"  Total Tokens: {totals_map.get('total_tokens', 0)}",
        f"  Estimated Cost USD: {data.get('estimated_cost_usd', '0')}",
    ]
    active_runs = data.get("active_runs") or []
    if active_runs:
        lines.append(f"Active Runs ({len(active_runs)}):")
        for run in active_runs:
            if isinstance(run, Mapping):
                proj = run.get("project")
                proj_name = proj.get("name", "") if isinstance(proj, Mapping) else ""
                stage = run.get("stage", "")
                run_status = run.get("run_status", "")
                lines.append(f"  - {proj_name}: stage={stage} status={run_status}")
    return "\n".join(lines)


def _render_mapping_text(data: Mapping[str, Any], *, title: str | None = None) -> str:
    keys = set(data.keys())
    if {"project", "current_stage", "artifacts"}.issubset(keys):
        return _render_inspection_text(data)
    if {"id", "type", "version", "checksum", "content"}.issubset(keys):
        return _render_artifact_detail_text(data)
    if {"task_id", "branch_name", "base_branch", "patch"}.issubset(keys):
        return _render_task_diff_text(data)
    if {"project_id", "checkpoint_verified", "resume_stage"}.issubset(keys):
        return _render_recovery_text(data)
    if {"project_id", "delivered", "summary"}.issubset(keys):
        return _render_delivery_text(data)
    if {"totals", "estimated_cost_usd", "active_runs", "projects"}.issubset(keys):
        return _render_overview_text(data)
    if {"artifact_id", "decision", "checks"}.issubset(keys):
        return _render_verification_text([data])

    lines: list[str] = []
    if title:
        lines.append(f"{sanitize_text(title)}:")
    for key, value in data.items():
        lines.extend(_render_kv(str(key), value, indent=2 if title else 0))
    return "\n".join(lines)


def _render_sequence_text(items: Sequence[Any], *, title: str | None = None) -> str:
    if not items:
        return f"{sanitize_text(title)}: (none)" if title else "(none)"

    if all(isinstance(item, Mapping) for item in items):
        sample_keys = set(items[0].keys())
        if {"id", "name", "repo_path", "lifecycle_stage"}.issubset(sample_keys):
            return _render_projects_text(items)
        if {"id", "title", "status"}.issubset(sample_keys):
            return _render_tasks_text(items)
        if {"id", "type", "version", "checksum"}.issubset(sample_keys):
            return _render_artifacts_text(items)
        if {"id", "run_id", "step_index", "stage", "checksum"}.issubset(sample_keys):
            return _render_checkpoints_text(items)
        if {"artifact_id", "decision", "checks"}.issubset(sample_keys):
            return _render_verification_text(items)
        if {"category", "actor", "action_or_event", "status_or_decision"}.issubset(sample_keys):
            return _render_logs_text(items)
        if {"id", "gate_type", "status"}.issubset(sample_keys):
            return _render_gates_text(items)

    lines: list[str] = []
    if title:
        lines.append(f"{sanitize_text(title)} ({len(items)}):")
    for index, item in enumerate(items, start=1):
        if isinstance(item, Mapping):
            lines.append(f"[{index}]")
            for key, value in item.items():
                lines.extend(_render_kv(str(key), value, indent=2))
        else:
            lines.append(f"- {sanitize_text(str(item))}")
    return "\n".join(lines)


def render_output(
    value: Any,
    *,
    output_format: OutputFormat = OutputFormat.JSON,
    title: str | None = None,
) -> str:
    """Render any CLI command payload as secret-safe JSON or human-readable text."""
    sanitized = sanitize_payload(value)
    if output_format == OutputFormat.JSON:
        return json.dumps(sanitized, indent=2, sort_keys=True, default=str)

    if isinstance(sanitized, Mapping):
        return sanitize_text(_render_mapping_text(sanitized, title=title))
    if isinstance(sanitized, Sequence) and not isinstance(sanitized, (str, bytes)):
        return sanitize_text(_render_sequence_text(sanitized, title=title))
    if sanitized is None:
        return "(none)"
    return sanitize_text(str(sanitized))
