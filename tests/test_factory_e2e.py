import subprocess
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import Engine
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

from frontman.agents.contracts import ArtifactType, FileEdit
from frontman.agents.implementer import _ImplementerPayload
from frontman.agents.task_planner import TaskDraft, _TaskPlanPayload
from frontman.core.errors import RecoveryError
from frontman.db.models import (
    ApprovalGate,
    Artifact,
    DeliveryReport,
    ExecutionLog,
    Project,
    SecurityAuditLog,
    Task,
    TokenUsage,
    WorkflowCheckpoint,
    WorkflowRun,
)
from frontman.db.repositories import (
    DeliveryReportRepository,
    ProjectRepository,
    TaskRepository,
)
from frontman.db.session import (
    check_db_connection,
    create_db_engine,
    create_session_factory,
    session_scope,
)
from frontman.llm.mock_provider import DeterministicMockProvider
from frontman.orchestrator.approvals import ApprovalError
from frontman.orchestrator.claiming import claim_next_tasks
from frontman.orchestrator.factory import FactoryOrchestrator
from frontman.orchestrator.state import WorkflowStage
from frontman.verification import VerificationRunner
from frontman.workspace.runner import CommandResult
from tests.test_db import resolve_test_database_url


class _PassRunner:
    def run(self, command: list[str], *, cwd: Path, **_: object) -> CommandResult:
        _ = cwd
        return CommandResult(command=command, returncode=0, stdout="ok", stderr="")


class _InMemoryStore:
    """In-memory relational state backing FactoryOrchestrator E2E tests."""

    def __init__(self) -> None:
        self.projects: dict[uuid.UUID, Project] = {}
        self.artifacts: dict[uuid.UUID, Artifact] = {}
        self.tasks: dict[uuid.UUID, Task] = {}
        self.gates: dict[uuid.UUID, ApprovalGate] = {}
        self.exec_logs: list[ExecutionLog] = []
        self.sec_logs: list[SecurityAuditLog] = []
        self.token_usage: list[TokenUsage] = []
        self.runs: dict[uuid.UUID, WorkflowRun] = {}
        self.checkpoints: list[WorkflowCheckpoint] = []
        self.delivery_reports: dict[uuid.UUID, DeliveryReport] = {}

    def session_factory(self) -> sessionmaker[Session]:
        store = self

        class _Factory:
            def __call__(self) -> "_InMemorySession":
                return _InMemorySession(store)

        return _Factory()  # type: ignore[return-value]


class _ExecuteResult:
    def __init__(self, rows: list[Any]) -> None:
        self._rows = rows

    def all(self) -> list[Any]:
        return list(self._rows)

    def one(self) -> Any:
        return self._rows[0]


class _InMemorySession:
    def __init__(self, store: _InMemoryStore) -> None:
        self._store = store

    def add(self, obj: Any) -> None:
        now = datetime.now(UTC)
        if getattr(obj, "id", None) is None:
            obj.id = uuid.uuid4()
        if hasattr(obj, "created_at") and getattr(obj, "created_at", None) is None:
            obj.created_at = now
        if hasattr(obj, "updated_at") and getattr(obj, "updated_at", None) is None:
            obj.updated_at = now

        if isinstance(obj, Project):
            if not obj.lifecycle_stage:
                obj.lifecycle_stage = "init"
            self._store.projects[obj.id] = obj
        elif isinstance(obj, Artifact):
            self._store.artifacts[obj.id] = obj
        elif isinstance(obj, Task):
            if not obj.status:
                obj.status = "pending"
            if obj.retry_count is None:
                obj.retry_count = 0
            if not obj.dependencies:
                obj.dependencies = []
            self._store.tasks[obj.id] = obj
        elif isinstance(obj, ApprovalGate):
            if not obj.status:
                obj.status = "pending"
            self._store.gates[obj.id] = obj
        elif isinstance(obj, ExecutionLog):
            self._store.exec_logs.append(obj)
        elif isinstance(obj, SecurityAuditLog):
            self._store.sec_logs.append(obj)
        elif isinstance(obj, TokenUsage):
            self._store.token_usage.append(obj)
        elif isinstance(obj, WorkflowRun):
            if getattr(obj, "started_at", None) is None:
                obj.started_at = now
            self._store.runs[obj.id] = obj
        elif isinstance(obj, WorkflowCheckpoint):
            self._store.checkpoints.append(obj)
        elif isinstance(obj, DeliveryReport):
            self._store.delivery_reports[obj.id] = obj

    def get(self, model: type[Any], obj_id: uuid.UUID) -> Any | None:
        mapping: dict[type[Any], dict[uuid.UUID, Any]] = {
            Project: self._store.projects,
            Artifact: self._store.artifacts,
            Task: self._store.tasks,
            ApprovalGate: self._store.gates,
            WorkflowRun: self._store.runs,
            DeliveryReport: self._store.delivery_reports,
        }
        bucket = mapping.get(model)
        return bucket.get(obj_id) if bucket is not None else None

    @staticmethod
    def _compile_params(stmt: Any) -> tuple[str, dict[str, Any]]:
        compiled = stmt.compile()
        return str(compiled), dict(compiled.params)

    @staticmethod
    def _uuid_values(params: dict[str, Any]) -> list[uuid.UUID]:
        out: list[uuid.UUID] = []
        for val in params.values():
            if isinstance(val, uuid.UUID):
                out.append(val)
        return out

    def scalars(self, stmt: Any) -> list[Any]:
        sql, params = self._compile_params(stmt)
        uuids = self._uuid_values(params)
        pid = uuids[0] if uuids else None

        if "FROM tasks" in sql:
            tasks = [t for t in self._store.tasks.values() if pid is None or t.project_id == pid]
            if "FOR UPDATE SKIP LOCKED" in sql:
                ready = [
                    t
                    for t in tasks
                    if t.status == "pending"
                    and all(dep.status == "completed" for dep in t.dependencies)
                ]
                limit_val = next(
                    (v for k, v in params.items() if "param" in k and isinstance(v, int)),
                    None,
                )
                return ready[:limit_val] if limit_val is not None else ready
            status_vals = [v for k, v in params.items() if "status" in k and isinstance(v, str)]
            if status_vals:
                tasks = [t for t in tasks if t.status == status_vals[0]]
            return tasks

        if "FROM projects" in sql:
            return list(self._store.projects.values())

        if "FROM artifacts" in sql:
            arts = [a for a in self._store.artifacts.values() if pid is None or a.project_id == pid]
            type_vals = [v for k, v in params.items() if "type" in k and isinstance(v, str)]
            if type_vals:
                arts = [a for a in arts if a.type == type_vals[0]]
            return sorted(arts, key=lambda a: (a.type, a.version))

        if "FROM approval_gates" in sql:
            gates = [g for g in self._store.gates.values() if pid is None or g.project_id == pid]
            if "approval_gates.status =" in sql:
                gates = [g for g in gates if g.status == "pending"]
            return gates

        if "FROM execution_logs" in sql:
            logs = [lg for lg in self._store.exec_logs if pid is None or lg.project_id == pid]
            limit_val = next(
                (v for k, v in params.items() if "param" in k and isinstance(v, int)),
                None,
            )
            return logs[:limit_val] if limit_val is not None else logs

        if "FROM security_audit_logs" in sql:
            sec = [lg for lg in self._store.sec_logs if pid is None or lg.project_id == pid]
            limit_val = next(
                (v for k, v in params.items() if "param" in k and isinstance(v, int)),
                None,
            )
            return sec[:limit_val] if limit_val is not None else sec

        if "FROM token_usage" in sql:
            records = sorted(
                (usage for usage in self._store.token_usage if usage.project_id == pid),
                key=lambda usage: usage.created_at,
            )
            if "DESC" in sql:
                records.reverse()
            limit_val = next(
                (
                    value
                    for key, value in params.items()
                    if "param" in key and isinstance(value, int)
                ),
                None,
            )
            return records[:limit_val] if limit_val is not None else records

        if "FROM workflow_runs" in sql:
            runs = [r for r in self._store.runs.values() if pid is None or r.project_id == pid]
            if "row_number" in sql:
                latest_by_project: dict[uuid.UUID, WorkflowRun] = {}
                for run in sorted(runs, key=lambda r: r.started_at):
                    latest_by_project[run.project_id] = run
                return list(latest_by_project.values())
            return runs

        if "FROM workflow_checkpoints" in sql:
            cps = list(self._store.checkpoints)
            proj_param = params.get("project_id_1")
            run_param = params.get("run_id_1")
            if proj_param is not None:
                cps = [cp for cp in cps if cp.project_id == proj_param]
            if run_param is not None:
                cps = [cp for cp in cps if cp.run_id == run_param]
            elif proj_param is None and pid is not None:
                cps = [cp for cp in cps if cp.run_id == pid]
            cps.sort(
                key=lambda cp: (
                    cp.created_at or datetime.min.replace(tzinfo=UTC),
                    cp.step_index,
                )
            )
            limit_val = next(
                (v for k, v in params.items() if "param" in k and isinstance(v, int)),
                None,
            )
            return cps[:limit_val] if limit_val is not None else cps

        return []

    def scalar(self, stmt: Any) -> Any:
        sql, params = self._compile_params(stmt)
        uuids = self._uuid_values(params)
        pid = uuids[0] if uuids else None

        if "max(artifacts.version)" in sql:
            type_vals = [v for k, v in params.items() if "type" in k and isinstance(v, str)]
            atype = type_vals[0] if type_vals else None
            versions = [
                a.version
                for a in self._store.artifacts.values()
                if a.project_id == pid and (atype is None or a.type == atype)
            ]
            return max(versions, default=0) + 1

        if "FROM artifacts" in sql:
            type_vals = [v for k, v in params.items() if "type" in k and isinstance(v, str)]
            atype = type_vals[0] if type_vals else None
            matches = [
                a
                for a in self._store.artifacts.values()
                if a.project_id == pid and (atype is None or a.type == atype)
            ]
            return max(matches, key=lambda a: a.version) if matches else None

        if "FROM workflow_runs" in sql:
            matches = [r for r in self._store.runs.values() if r.project_id == pid]
            return matches[-1] if matches else None

        if "max(workflow_checkpoints.step_index)" in sql:
            steps = [cp.step_index for cp in self._store.checkpoints if cp.run_id == pid]
            return max(steps, default=-1) + 1

        if "FROM workflow_checkpoints" in sql:
            if "workflow_checkpoints.run_id" in sql:
                cps = [cp for cp in self._store.checkpoints if cp.run_id == pid]
            else:
                cps = [cp for cp in self._store.checkpoints if cp.project_id == pid]
            return max(cps, key=lambda c: c.step_index) if cps else None

        if "FROM delivery_reports" in sql:
            reports = [r for r in self._store.delivery_reports.values() if r.project_id == pid]
            return reports[-1] if reports else None

        return None

    def execute(self, stmt: Any) -> _ExecuteResult:
        sql, params = self._compile_params(stmt)
        if "FROM tasks" in sql and "GROUP BY" in sql:
            task_counts: dict[tuple[uuid.UUID, str], int] = {}
            for task in self._store.tasks.values():
                key = (task.project_id, task.status)
                task_counts[key] = task_counts.get(key, 0) + 1
            return _ExecuteResult(
                [(pid, status, count) for (pid, status), count in task_counts.items()]
            )
        if "FROM approval_gates" in sql and "GROUP BY" in sql:
            gate_counts: dict[uuid.UUID, int] = {}
            for gate in self._store.gates.values():
                if "approval_gates.status =" in sql and gate.status != "pending":
                    continue
                gate_counts[gate.project_id] = gate_counts.get(gate.project_id, 0) + 1
            return _ExecuteResult(list(gate_counts.items()))
        if "FROM token_usage" in sql:
            if "GROUP BY" in sql:
                by_project: dict[uuid.UUID, tuple[int, Decimal]] = {}
                for u in self._store.token_usage:
                    prev_tok, prev_cost = by_project.get(u.project_id, (0, Decimal("0.000000")))
                    by_project[u.project_id] = (
                        prev_tok + u.prompt_tokens + u.completion_tokens,
                        prev_cost + (u.cost_usd or Decimal("0.000000")),
                    )
                return _ExecuteResult([(pid, tok, cost) for pid, (tok, cost) in by_project.items()])
            uuids = self._uuid_values(params)
            pid = uuids[0] if uuids else None
            entries = [u for u in self._store.token_usage if u.project_id == pid]
            total_tok = sum(u.prompt_tokens + u.completion_tokens for u in entries)
            total_cost = sum((u.cost_usd or Decimal("0.000000")) for u in entries)
            return _ExecuteResult([(total_tok, total_cost)])
        return _ExecuteResult([])

    def flush(self) -> None:
        return None

    def commit(self) -> None:
        return None

    def rollback(self) -> None:
        return None

    def close(self) -> None:
        return None


def _init_repo(repo: Path) -> None:
    subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
    subprocess.run(
        ["git", "config", "user.email", "test@example.com"],
        cwd=repo,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "config", "user.name", "Test User"],
        cwd=repo,
        check=True,
        capture_output=True,
    )
    (repo / "tests").mkdir()
    (repo / "src").mkdir()
    (repo / "pyproject.toml").write_text("[tool.ruff]\n[tool.mypy]\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)


def test_factory_lists_recent_persisted_token_usage(tmp_path: Path) -> None:
    store = _InMemoryStore()
    factory = FactoryOrchestrator.for_testing(
        session_factory=store.session_factory(),
        use_budget_store=False,
        record_token_usage=False,
    )
    project = factory.create_project("usage-sample", tmp_path)
    factory._record_token_usage(
        project_id=project.id,
        task_id=None,
        agent_role="planner",
        provider="mock",
        model="deterministic",
        prompt_tokens=12,
        completion_tokens=8,
        cost_usd=Decimal("0.000120"),
        status="completed",
    )
    factory._record_token_usage(
        project_id=project.id,
        task_id=None,
        agent_role="architect",
        provider="mock",
        model="deterministic",
        prompt_tokens=16,
        completion_tokens=9,
        cost_usd=Decimal("0.000160"),
        status="completed",
    )

    usage = factory.list_usage(project.id, limit=1)

    assert len(usage) == 1
    assert usage[0].agent_role == "architect"
    assert usage[0].total_tokens == 25
    assert usage[0].cost_usd == Decimal("0.000160")


@pytest.mark.asyncio
async def test_factory_orchestrator_full_idea_to_delivery_e2e(tmp_path: Path) -> None:
    repo = tmp_path / "todo_repo"
    repo.mkdir()
    _init_repo(repo)

    store = _InMemoryStore()
    provider = DeterministicMockProvider()
    provider.enqueue_for_schema(
        "_TaskPlanPayload",
        _TaskPlanPayload(
            tasks=[
                TaskDraft(
                    key="models",
                    title="Create Todo model",
                    description="Create todo dataclass",
                    acceptance_criteria="Model imports cleanly",
                    depends_on=[],
                ),
                TaskDraft(
                    key="service",
                    title="Create Todo service",
                    description="Create in-memory todo service",
                    acceptance_criteria="Service passes checks",
                    depends_on=["models"],
                ),
            ]
        ),
    )
    provider.enqueue_for_schema(
        "_ImplementerPayload",
        _ImplementerPayload(
            changed_files=["src/models.py"],
            summary="Create todo model",
            blockers=[],
            file_edits=[
                FileEdit(
                    path="src/models.py",
                    content="class Todo:\n    pass\n",
                    action="create",
                )
            ],
        ),
        _ImplementerPayload(
            changed_files=["src/service.py"],
            summary="Create todo service",
            blockers=[],
            file_edits=[
                FileEdit(
                    path="src/service.py",
                    content="def create_todo(title: str) -> str:\n    return title\n",
                    action="create",
                )
            ],
        ),
    )

    factory = FactoryOrchestrator.for_testing(
        session_factory=store.session_factory(),
        llm_provider=provider,
        verification_runner=VerificationRunner(command_runner=_PassRunner()),  # type: ignore[arg-type]
        use_budget_store=False,
    )

    proj = factory.create_project("todo-api", repo, token_budget=250_000)
    assert len(factory.list_projects()) == 1

    # 1. Submit idea -> Requirements + Spec -> GATE_SPEC_ARCH
    p1 = await factory.submit_idea(proj.id, "Build a Todo API service")
    assert p1.stage == WorkflowStage.GATE_SPEC_ARCH
    assert p1.pending_gate_id is not None

    # Approve spec_arch
    pending_gates = factory.list_approvals(proj.id, pending_only=True)
    assert len(pending_gates) == 1
    factory.resolve_approval(pending_gates[0].id, approved=True, feedback="Approved spec")

    # 2. Run project -> Architecture + Task Plan -> GATE_TASK_PLAN
    p2 = await factory.run_project(proj.id)
    assert p2.stage == WorkflowStage.GATE_TASK_PLAN
    assert p2.pending_gate_id is not None
    tasks = factory.list_tasks(proj.id)
    assert len(tasks) == 2

    # Approve task_plan
    factory.resolve_approval(p2.pending_gate_id, approved=True)

    # 3. Run project -> Implementation, verification, security, integration -> GATE_DELIVERY
    p3 = await factory.run_project(proj.id, max_concurrency=2)
    assert p3.stage == WorkflowStage.GATE_DELIVERY
    assert p3.pending_gate_id is not None

    # Delivery before final approval fails closed
    with pytest.raises(ApprovalError) as exc_unapproved:
        await factory.deliver_project(proj.id)
    assert exc_unapproved.value.code == "GATE_NOT_APPROVED"

    # Approve final delivery gate -> deliver_project merges to main and writes DeliveryReport
    resolved_delivery_gate = factory.resolve_approval(
        p3.pending_gate_id, approved=True, feedback="Ship it"
    )
    assert resolved_delivery_gate.status == "approved"
    delivery_gates = factory.list_approvals(proj.id, pending_only=False)
    assert any(
        gate.id == p3.pending_gate_id
        and gate.gate_type == "final_delivery"
        and gate.status == "approved"
        for gate in delivery_gates
    )
    delivery = await factory.deliver_project(proj.id)
    assert delivery.delivered is True
    assert delivery.delivery_report_id is not None
    assert delivery.artifact_id is not None
    assert delivery.total_tasks == 2
    assert delivery.completed_tasks == 2
    assert delivery.total_tokens > 0
    assert (repo / "src" / "models.py").is_file()
    assert (repo / "src" / "service.py").is_file()

    inspection = factory.inspect_project(proj.id)
    assert inspection.current_stage == WorkflowStage.DELIVERED.value
    assert inspection.completed_tasks == 2
    assert inspection.total_tokens > 0

    artifacts = factory.list_artifacts(proj.id, verify_checksums=True)
    artifact_types = {a.type for a in artifacts}
    assert {
        ArtifactType.REQUIREMENTS.value,
        ArtifactType.SPEC.value,
        ArtifactType.ARCHITECTURE.value,
        ArtifactType.TASK_PLAN.value,
        ArtifactType.VERIFICATION_EVIDENCE.value,
        ArtifactType.DELIVERY_REPORT.value,
    }.issubset(artifact_types)
    assert all(a.integrity_valid is True for a in artifacts)

    exec_logs = factory.list_logs(proj.id, security=False, limit=100)
    sec_logs = factory.list_logs(proj.id, security=True, limit=100)
    assert len(exec_logs) > 0
    assert len(sec_logs) > 0

    overview = factory.get_overview()
    assert overview.totals.projects == 1
    assert overview.totals.completed_tasks == 2
    assert overview.totals.total_tokens > 0

    checkpoints = factory.list_checkpoints(proj.id)
    assert len(checkpoints) >= 4
    assert checkpoints[-1].stage == WorkflowStage.DELIVERED.value

    evidence = factory.list_verification_evidence(proj.id)
    assert len(evidence) >= 2
    assert all(ev.integrity_valid is True and ev.decision == "PASS" for ev in evidence)

    delivery_art = factory.get_artifact(proj.id, delivery.artifact_id, verify_checksum=True)
    assert delivery_art.integrity_valid is True
    assert "todo-api" in delivery_art.content


@pytest.mark.asyncio
async def test_factory_gate_rejection_and_high_risk_pause_resume(tmp_path: Path) -> None:
    repo = tmp_path / "risk_repo"
    repo.mkdir()
    _init_repo(repo)

    store = _InMemoryStore()
    provider = DeterministicMockProvider()
    provider.enqueue_for_schema(
        "_TaskPlanPayload",
        _TaskPlanPayload(
            tasks=[
                TaskDraft(
                    key="runner",
                    title="Add script runner",
                    description="Implement safe runner helper",
                    acceptance_criteria="Security scan passes",
                    depends_on=[],
                )
            ]
        ),
    )
    provider.enqueue_for_schema(
        "_ImplementerPayload",
        _ImplementerPayload(
            changed_files=["src/helper.py"],
            summary="Unsafe subprocess draft",
            blockers=[],
            file_edits=[
                FileEdit(
                    path="src/helper.py",
                    content="import subprocess\nsubprocess.run('echo 1', shell=True)\n",
                    action="create",
                )
            ],
        ),
        _ImplementerPayload(
            changed_files=["src/helper.py"],
            summary="Safe helper after review",
            blockers=[],
            file_edits=[
                FileEdit(
                    path="src/helper.py",
                    content="def ping() -> str:\n    return 'ok'\n",
                    action="create",
                )
            ],
        ),
    )

    factory = FactoryOrchestrator.for_testing(
        session_factory=store.session_factory(),
        llm_provider=provider,
        verification_runner=VerificationRunner(command_runner=_PassRunner()),  # type: ignore[arg-type]
        use_budget_store=False,
    )

    proj = factory.create_project("risk-demo", repo)
    p1 = await factory.submit_idea(proj.id, "Build CLI helper")
    assert p1.pending_gate_id is not None

    # Reject spec_arch -> re-plan -> v2 requirements & spec
    factory.resolve_approval(p1.pending_gate_id, approved=False, feedback="Clarify CLI constraints")
    p1_replan = await factory.run_project(proj.id)
    assert p1_replan.stage == WorkflowStage.GATE_SPEC_ARCH
    assert p1_replan.pending_gate_id is not None
    req_arts = factory.list_artifacts(proj.id, artifact_type=ArtifactType.REQUIREMENTS.value)
    assert [a.version for a in req_arts] == [1, 2]

    # Approve v2 spec_arch -> task planning -> approve task_plan
    factory.resolve_approval(p1_replan.pending_gate_id, approved=True)
    p2 = await factory.run_project(proj.id)
    assert p2.stage == WorkflowStage.GATE_TASK_PLAN
    assert p2.pending_gate_id is not None
    factory.resolve_approval(p2.pending_gate_id, approved=True)

    # Run tasks -> security reviewer triggers GATE_HIGH_RISK
    p_risk = await factory.run_project(proj.id)
    assert p_risk.stage == WorkflowStage.GATE_HIGH_RISK
    assert p_risk.pending_gate_id is not None
    assert p_risk.high_risk_reason is not None

    # Approve high-risk gate -> task is unblocked and resumes cleanly to GATE_DELIVERY
    factory.resolve_approval(
        p_risk.pending_gate_id, approved=True, feedback="Safe rewrite approved"
    )
    p_resumed = await factory.run_project(proj.id)
    assert p_resumed.stage == WorkflowStage.GATE_DELIVERY
    assert p_resumed.pending_gate_id is not None


@pytest.mark.asyncio
async def test_factory_crash_recovery_and_tampered_checkpoint(tmp_path: Path) -> None:
    repo = tmp_path / "rec_repo"
    repo.mkdir()
    _init_repo(repo)

    store = _InMemoryStore()
    provider = DeterministicMockProvider()
    provider.enqueue_for_schema(
        "_TaskPlanPayload",
        _TaskPlanPayload(
            tasks=[
                TaskDraft(
                    key="t1",
                    title="Task 1",
                    description="Create module 1",
                    acceptance_criteria="Checks pass",
                    depends_on=[],
                )
            ]
        ),
    )
    provider.enqueue_for_schema(
        "_ImplementerPayload",
        _ImplementerPayload(
            changed_files=["src/mod1.py"],
            summary="Create mod1",
            blockers=[],
            file_edits=[FileEdit(path="src/mod1.py", content="X = 1\n", action="create")],
        ),
    )

    factory = FactoryOrchestrator.for_testing(
        session_factory=store.session_factory(),
        llm_provider=provider,
        verification_runner=VerificationRunner(command_runner=_PassRunner()),  # type: ignore[arg-type]
        use_budget_store=False,
    )
    proj = factory.create_project("rec-demo", repo)
    p1 = await factory.submit_idea(proj.id, "Recoverable app")
    assert p1.pending_gate_id is not None
    factory.resolve_approval(p1.pending_gate_id, approved=True)
    p2 = await factory.run_project(proj.id)
    assert p2.pending_gate_id is not None
    factory.resolve_approval(p2.pending_gate_id, approved=True)

    # Simulate crash while task is claimed
    task = next(iter(store.tasks.values()))
    task.status = "claimed"
    task.claimed_by = "crashed-worker"

    plan = factory.recover_project(proj.id)
    assert plan.checkpoint_verified is True
    assert task.status == "pending"
    assert str(task.id) in plan.reset_task_ids

    p_done = await factory.run_project(proj.id)
    assert p_done.stage == WorkflowStage.GATE_DELIVERY

    # Tampering checkpoint fails closed on recover_project and run_project
    store.checkpoints[-1].checksum = "sha256:tampered"
    with pytest.raises(RecoveryError) as exc_rec:
        factory.recover_project(proj.id)
    assert exc_rec.value.code == "CHECKPOINT_CHECKSUM_MISMATCH"

    with pytest.raises(RecoveryError) as exc_run:
        await factory.run_project(proj.id)
    assert exc_run.value.code == "CHECKPOINT_CHECKSUM_MISMATCH"


@pytest.fixture(scope="module")
def pg_engine() -> Iterator[Engine]:
    try:
        url = resolve_test_database_url()
    except RuntimeError as exc:
        pytest.fail(str(exc))
    engine = create_db_engine(url)
    try:
        check_db_connection(engine)
    except OperationalError:
        engine.dispose()
        pytest.skip("PostgreSQL is not reachable from this environment")
    yield engine
    engine.dispose()


@pytest.fixture(scope="module")
def pg_session_factory(pg_engine: Engine) -> Iterator[sessionmaker[Session]]:
    url = resolve_test_database_url()
    cfg = Config("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", url.get_secret_value())
    command.upgrade(cfg, "head")
    yield create_session_factory(pg_engine)
    command.downgrade(cfg, "base")
    command.upgrade(cfg, "head")


@pytest.mark.asyncio
async def test_postgresql_factory_e2e_and_skip_locked_claiming(
    pg_session_factory: sessionmaker[Session],
    tmp_path: Path,
) -> None:
    repo = tmp_path / "pg_repo"
    repo.mkdir()
    _init_repo(repo)

    # Verify concurrent FOR UPDATE SKIP LOCKED claiming across two independent DB sessions
    with session_scope(pg_session_factory) as s_seed:
        proj_rec = ProjectRepository().create(s_seed, name="skip-locked", repo_path=str(repo))
        t1 = TaskRepository().create(s_seed, proj_rec.id, "T1", "D1", "AC1")
        t2 = TaskRepository().create(s_seed, proj_rec.id, "T2", "D2", "AC2")
        pid = proj_rec.id

    s_a = pg_session_factory()
    s_b = pg_session_factory()
    try:
        claimed_a = claim_next_tasks(s_a, project_id=pid, worker_id="worker-a", limit=1)
        claimed_b = claim_next_tasks(s_b, project_id=pid, worker_id="worker-b", limit=1)
        assert len(claimed_a) == 1
        assert len(claimed_b) == 1
        assert {claimed_a[0].id, claimed_b[0].id} == {t1.id, t2.id}
        s_a.commit()
        s_b.commit()
    finally:
        s_a.close()
        s_b.close()

    # Run full FactoryOrchestrator E2E against isolated PostgreSQL TEST_DATABASE_URL
    provider = DeterministicMockProvider()
    provider.enqueue_for_schema(
        "_ImplementerPayload",
        _ImplementerPayload(
            changed_files=["src/pg_mod.py"],
            summary="Create pg_mod",
            blockers=[],
            file_edits=[FileEdit(path="src/pg_mod.py", content="OK = True\n", action="create")],
        ),
        _ImplementerPayload(
            changed_files=["src/pg_app.py"],
            summary="Create pg_app",
            blockers=[],
            file_edits=[FileEdit(path="src/pg_app.py", content="RUN = True\n", action="create")],
        ),
    )

    factory = FactoryOrchestrator.for_testing(
        session_factory=pg_session_factory,
        llm_provider=provider,
        verification_runner=VerificationRunner(command_runner=_PassRunner()),  # type: ignore[arg-type]
        use_budget_store=True,
    )
    project = factory.create_project("pg-e2e", repo, token_budget=200_000)

    p1 = await factory.submit_idea(project.id, "Build PostgreSQL verified API")
    assert p1.pending_gate_id is not None
    factory.resolve_approval(p1.pending_gate_id, approved=True)

    p2 = await factory.run_project(project.id)
    assert p2.pending_gate_id is not None
    factory.resolve_approval(p2.pending_gate_id, approved=True)

    p3 = await factory.run_project(project.id, max_concurrency=2)
    assert p3.stage == WorkflowStage.GATE_DELIVERY
    assert p3.pending_gate_id is not None
    factory.resolve_approval(p3.pending_gate_id, approved=True)

    outcome = await factory.deliver_project(project.id)
    assert outcome.delivered is True
    assert outcome.delivery_report_id is not None

    with session_scope(pg_session_factory) as s_check:
        report = DeliveryReportRepository().get_latest_for_project(s_check, project.id)
        assert report is not None
        assert report.id == outcome.delivery_report_id
        assert report.checksum.startswith("sha256:")
