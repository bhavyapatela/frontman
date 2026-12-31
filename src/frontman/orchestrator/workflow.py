import json
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy.orm import Session, sessionmaker

from frontman.agents.architect import ArchitectAgent
from frontman.agents.contracts import (
    AgentContext,
    AgentOutput,
    AgentStatus,
    ArchitectInput,
    ArchitectOutput,
    ArtifactReference,
    ArtifactType,
    PlannerInput,
    PlannerOutput,
)
from frontman.agents.planner import PlannerAgent
from frontman.agents.task_planner import TaskPlannerAgent, TaskPlannerInput, TaskPlannerOutput
from frontman.db.repositories import (
    ExecutionLogRepository,
    ProjectRepository,
    TaskRepository,
    WorkflowCheckpointRepository,
    WorkflowRunRepository,
)
from frontman.db.session import session_scope
from frontman.orchestrator.approvals import ApprovalManager, GateType
from frontman.orchestrator.artifacts import ArtifactService
from frontman.orchestrator.graph import (
    PAUSABLE_GATES,
    TERMINAL_STAGES,
    FrontmanStateGraph,
)
from frontman.orchestrator.state import (
    WorkflowStage,
    WorkflowState,
    compute_checkpoint_checksum,
)
from frontman.security.audit import AuditSeverity, SecurityAuditService


class FrontmanWorkflow:
    """High-level workflow coordinator backed by ``FrontmanStateGraph`` and repositories."""

    def __init__(
        self,
        planner: PlannerAgent,
        architect: ArchitectAgent,
        task_planner: TaskPlannerAgent,
        *,
        session_factory: sessionmaker[Session] | None = None,
        artifact_service: ArtifactService | None = None,
        approval_manager: ApprovalManager | None = None,
        audit_service: SecurityAuditService | None = None,
        graph: FrontmanStateGraph | None = None,
        run_repo: WorkflowRunRepository | None = None,
        checkpoint_repo: WorkflowCheckpointRepository | None = None,
        task_repo: TaskRepository | None = None,
        project_repo: ProjectRepository | None = None,
        log_repo: ExecutionLogRepository | None = None,
        scheduler: Any | None = None,
        integrator: Any | None = None,
        delivery_coordinator: Any | None = None,
        security_reviewer: Any | None = None,
    ) -> None:
        self._planner = planner
        self._architect = architect
        self._task_planner = task_planner
        self._session_factory = session_factory
        self._artifact_service = artifact_service or ArtifactService()
        self._audit_service = audit_service
        self._log_repo = log_repo or ExecutionLogRepository()
        self._approval_manager = approval_manager or ApprovalManager(
            audit_service=audit_service,
            log_repo=self._log_repo,
        )
        self._run_repo = run_repo or WorkflowRunRepository()
        self._checkpoint_repo = checkpoint_repo or WorkflowCheckpointRepository()
        self._task_repo = task_repo or TaskRepository()
        self._project_repo = project_repo or ProjectRepository()
        self._scheduler = scheduler
        self._integrator = integrator
        self._delivery_coordinator = delivery_coordinator
        self._security_reviewer = security_reviewer
        self.checkpoints: list[dict[str, Any]] = []

        self._graph = graph or FrontmanStateGraph()
        self._graph.register_node(WorkflowStage.PLANNING, self._node_planning)
        self._graph.register_node(WorkflowStage.TASK_PLANNING, self._node_task_planning)
        self._graph.set_checkpoint_hook(self._record_checkpoint)

    @property
    def graph(self) -> FrontmanStateGraph:
        return self._graph

    def _ensure_run_record(self, state: WorkflowState) -> WorkflowState:
        if self._session_factory is None or state.run_id is not None:
            return state
        with session_scope(self._session_factory) as session:
            run = self._run_repo.create(
                session,
                project_id=state.project_id,
                raw_idea=state.raw_idea or "Software project",
                current_stage=state.stage.value,
                status="running",
                pending_gate_id=state.pending_gate_id,
            )
            state.run_id = run.id
        return state

    def _sync_run_status(self, session: Session, state: WorkflowState) -> None:
        if state.run_id is not None:
            if state.stage in PAUSABLE_GATES:
                run_status = "waiting_approval"
            elif state.stage == WorkflowStage.DELIVERED:
                run_status = "completed"
            elif state.stage == WorkflowStage.FAILED:
                run_status = "failed"
            elif state.stage == WorkflowStage.BLOCKED:
                run_status = "blocked"
            else:
                run_status = "running"

            completed_at = datetime.now(UTC) if state.stage in TERMINAL_STAGES else None
            self._run_repo.update_state(
                session,
                state.run_id,
                current_stage=state.stage.value,
                status=run_status,
                pending_gate_id=state.pending_gate_id,
                clear_pending_gate=state.pending_gate_id is None,
                last_error=state.last_error,
                clear_last_error=state.last_error is None,
                completed_at=completed_at,
            )
        if self._project_repo.get(session, state.project_id) is not None:
            self._project_repo.update_stage(session, state.project_id, state.stage.value)

    def _persist_checkpoint(
        self,
        session: Session | None,
        state: WorkflowState,
        *,
        step_index: int | None = None,
    ) -> dict[str, Any]:
        payload = state.to_checkpoint_payload()
        checksum = compute_checkpoint_checksum(payload)
        entry = {
            "step_index": step_index if step_index is not None else len(self.checkpoints),
            "stage": state.stage.value,
            "state_payload": payload,
            "checksum": checksum,
        }
        self.checkpoints.append(entry)
        if session is not None and state.run_id is not None:
            db_step = self._checkpoint_repo.get_next_step_index(session, state.run_id)
            self._checkpoint_repo.create(
                session,
                run_id=state.run_id,
                project_id=state.project_id,
                step_index=db_step,
                stage=state.stage.value,
                state_payload=payload,
                checksum=checksum,
            )
            entry["step_index"] = db_step
        return entry

    def _record_checkpoint(
        self,
        step_index: int,
        _executed_stage: WorkflowStage,
        state: WorkflowState,
    ) -> None:
        if self._session_factory is not None:
            with session_scope(self._session_factory) as session:
                self._persist_checkpoint(session, state, step_index=step_index)
            return
        self._persist_checkpoint(None, state, step_index=step_index)

    @staticmethod
    def _extract_agent_failure(output: AgentOutput, default_msg: str) -> str:
        if output.errors:
            return "; ".join(err.message for err in output.errors)
        return default_msg

    @staticmethod
    def _serialize_requirements(raw_idea: str, output: PlannerOutput, feedback: str | None) -> str:
        payload = {
            "raw_idea": raw_idea,
            "functional_requirements": list(output.functional_requirements),
            "non_functional_requirements": list(output.non_functional_requirements),
            "missing_information": list(output.missing_information),
            "assumptions": list(output.assumptions),
            "risks": list(output.risks),
            "feedback": feedback,
        }
        return json.dumps(payload, indent=2, sort_keys=True)

    @staticmethod
    def _serialize_spec(raw_idea: str, output: PlannerOutput, feedback: str | None) -> str:
        payload = {
            "summary": raw_idea,
            "functional_scope": list(output.functional_requirements),
            "non_functional_constraints": list(output.non_functional_requirements),
            "assumptions": list(output.assumptions),
            "known_risks": list(output.risks),
            "open_questions": list(output.missing_information),
            "revision_feedback": feedback,
        }
        return json.dumps(payload, indent=2, sort_keys=True)

    def _fail_state(self, state: WorkflowState, message: str) -> WorkflowState:
        state.last_error = message
        state.pending_gate_id = None
        state.stage = WorkflowStage.FAILED
        if self._session_factory is not None:
            with session_scope(self._session_factory) as session:
                self._sync_run_status(session, state)
        return state

    async def _node_planning(self, state: WorkflowState) -> WorkflowState:
        ctx = AgentContext(project_id=state.project_id)
        effective_idea = state.raw_idea or "Software project"
        planner_output = await self._planner.run(
            PlannerInput(
                context=ctx,
                instructions="Produce structured requirements.",
                raw_idea=effective_idea,
                feedback=state.feedback,
            )
        )
        if planner_output.status == AgentStatus.FAILED:
            return self._fail_state(
                state,
                self._extract_agent_failure(planner_output, "PlannerAgent failed."),
            )

        req_content = self._serialize_requirements(effective_idea, planner_output, state.feedback)
        spec_content = self._serialize_spec(effective_idea, planner_output, state.feedback)

        if self._session_factory is not None:
            with session_scope(self._session_factory) as session:
                req_art = self._artifact_service.create_artifact(
                    session,
                    project_id=state.project_id,
                    artifact_type=ArtifactType.REQUIREMENTS,
                    content=req_content,
                )
                spec_art = self._artifact_service.create_artifact(
                    session,
                    project_id=state.project_id,
                    artifact_type=ArtifactType.SPEC,
                    content=spec_content,
                )
                gate = self._approval_manager.ensure_pending_gate(
                    session,
                    project_id=state.project_id,
                    gate_type=GateType.SPEC_ARCH,
                )
                if planner_output.status == AgentStatus.NEEDS_INPUT:
                    self._log_repo.append(
                        session,
                        project_id=state.project_id,
                        agent_role="planner",
                        action="clarification_requested",
                        status="needs_input",
                        details={
                            "missing_information": list(planner_output.missing_information),
                        },
                    )
                state.artifact_ids[ArtifactType.REQUIREMENTS.value] = req_art.id
                state.artifact_ids[ArtifactType.SPEC.value] = spec_art.id
                state.pending_gate_id = gate.id
                state.stage = WorkflowStage.GATE_SPEC_ARCH
                self._sync_run_status(session, state)
            return state

        req_art = self._artifact_service.create_artifact(
            None,
            project_id=state.project_id,
            artifact_type=ArtifactType.REQUIREMENTS,
            content=req_content,
        )
        spec_art = self._artifact_service.create_artifact(
            None,
            project_id=state.project_id,
            artifact_type=ArtifactType.SPEC,
            content=spec_content,
        )
        gate = self._approval_manager.ensure_pending_gate(
            None,
            project_id=state.project_id,
            gate_type=GateType.SPEC_ARCH,
        )
        state.artifact_ids[ArtifactType.REQUIREMENTS.value] = req_art.id
        state.artifact_ids[ArtifactType.SPEC.value] = spec_art.id
        state.pending_gate_id = gate.id
        state.stage = WorkflowStage.GATE_SPEC_ARCH
        return state

    @staticmethod
    def _serialize_architecture(output: ArchitectOutput, feedback: str | None) -> str:
        payload = {
            "components": list(output.components),
            "interfaces": list(output.interfaces),
            "data_flows": list(output.data_flows),
            "technology_tradeoffs": list(output.technology_tradeoffs),
            "architectural_risks": list(output.architectural_risks),
            "feedback": feedback,
        }
        return json.dumps(payload, indent=2, sort_keys=True)

    @staticmethod
    def _serialize_task_plan(output: TaskPlannerOutput, feedback: str | None) -> str:
        payload = {
            "tasks": [draft.model_dump(mode="json") for draft in output.tasks],
            "feedback": feedback,
        }
        return json.dumps(payload, indent=2, sort_keys=True)

    def _build_context_refs(
        self,
        session: Session | None,
        project_id: UUID,
        artifact_types: tuple[ArtifactType, ...],
    ) -> list[ArtifactReference]:
        refs: list[ArtifactReference] = []
        for art_type in artifact_types:
            art = self._artifact_service.get_latest(session, project_id, art_type)
            if art is not None:
                refs.append(
                    ArtifactReference(
                        artifact_id=art.id,
                        artifact_type=art_type,
                        version=art.version,
                        checksum=art.checksum,
                    )
                )
        return refs

    def _materialize_tasks(
        self,
        session: Session,
        project_id: UUID,
        task_plan_output: TaskPlannerOutput,
    ) -> list[UUID]:
        key_to_task_id: dict[str, UUID] = {}
        created_ids: list[UUID] = []
        for draft in task_plan_output.tasks:
            if draft.key in key_to_task_id:
                raise ValueError(f"Duplicate task key in task plan: {draft.key}")
            task = self._task_repo.create(
                session,
                project_id=project_id,
                title=draft.title,
                description=draft.description,
                acceptance_criteria=draft.acceptance_criteria,
            )
            key_to_task_id[draft.key] = task.id
            created_ids.append(task.id)

        for draft in task_plan_output.tasks:
            task_id = key_to_task_id[draft.key]
            for dep_key in draft.depends_on:
                dep_id = key_to_task_id.get(dep_key)
                if dep_id is None:
                    raise ValueError(
                        f"Task '{draft.key}' references unknown dependency '{dep_key}'."
                    )
                self._task_repo.add_dependency(session, task_id, dep_id)
        return created_ids

    async def _node_task_planning(self, state: WorkflowState) -> WorkflowState:
        if self._session_factory is not None:
            with session_scope(self._session_factory) as session:
                arch_refs = self._build_context_refs(
                    session,
                    state.project_id,
                    (ArtifactType.REQUIREMENTS, ArtifactType.SPEC),
                )
        else:
            arch_refs = self._build_context_refs(
                None,
                state.project_id,
                (ArtifactType.REQUIREMENTS, ArtifactType.SPEC),
            )

        arch_ctx = AgentContext(project_id=state.project_id, artifact_refs=arch_refs)
        architect_output = await self._architect.run(
            ArchitectInput(
                context=arch_ctx,
                instructions="Produce technical architecture.",
                feedback=state.feedback,
            )
        )
        if architect_output.status == AgentStatus.FAILED:
            return self._fail_state(
                state,
                self._extract_agent_failure(architect_output, "ArchitectAgent failed."),
            )

        arch_content = self._serialize_architecture(architect_output, state.feedback)
        if self._session_factory is not None:
            with session_scope(self._session_factory) as session:
                arch_art = self._artifact_service.create_artifact(
                    session,
                    project_id=state.project_id,
                    artifact_type=ArtifactType.ARCHITECTURE,
                    content=arch_content,
                )
                state.artifact_ids[ArtifactType.ARCHITECTURE.value] = arch_art.id
                tp_refs = self._build_context_refs(
                    session,
                    state.project_id,
                    (ArtifactType.REQUIREMENTS, ArtifactType.SPEC, ArtifactType.ARCHITECTURE),
                )
        else:
            arch_art = self._artifact_service.create_artifact(
                None,
                project_id=state.project_id,
                artifact_type=ArtifactType.ARCHITECTURE,
                content=arch_content,
            )
            state.artifact_ids[ArtifactType.ARCHITECTURE.value] = arch_art.id
            tp_refs = self._build_context_refs(
                None,
                state.project_id,
                (ArtifactType.REQUIREMENTS, ArtifactType.SPEC, ArtifactType.ARCHITECTURE),
            )

        tp_ctx = AgentContext(project_id=state.project_id, artifact_refs=tp_refs)
        task_plan_output = await self._task_planner.run(
            TaskPlannerInput(
                context=tp_ctx,
                instructions="Decompose into dependency-aware tasks.",
                feedback=state.feedback,
            )
        )
        if task_plan_output.status == AgentStatus.FAILED:
            return self._fail_state(
                state,
                self._extract_agent_failure(task_plan_output, "TaskPlannerAgent failed."),
            )

        tp_content = self._serialize_task_plan(task_plan_output, state.feedback)
        if self._session_factory is not None:
            try:
                with session_scope(self._session_factory) as session:
                    tp_art = self._artifact_service.create_artifact(
                        session,
                        project_id=state.project_id,
                        artifact_type=ArtifactType.TASK_PLAN,
                        content=tp_content,
                    )
                    task_ids = self._materialize_tasks(session, state.project_id, task_plan_output)
                    gate = self._approval_manager.ensure_pending_gate(
                        session,
                        project_id=state.project_id,
                        gate_type=GateType.TASK_PLAN,
                    )
                    state.artifact_ids[ArtifactType.TASK_PLAN.value] = tp_art.id
                    state.active_task_ids = task_ids
                    state.pending_gate_id = gate.id
                    state.stage = WorkflowStage.GATE_TASK_PLAN
                    self._sync_run_status(session, state)
            except Exception as exc:
                return self._fail_state(state, str(exc))
            return state

        tp_art = self._artifact_service.create_artifact(
            None,
            project_id=state.project_id,
            artifact_type=ArtifactType.TASK_PLAN,
            content=tp_content,
        )
        gate = self._approval_manager.ensure_pending_gate(
            None,
            project_id=state.project_id,
            gate_type=GateType.TASK_PLAN,
        )
        state.artifact_ids[ArtifactType.TASK_PLAN.value] = tp_art.id
        state.pending_gate_id = gate.id
        state.stage = WorkflowStage.GATE_TASK_PLAN
        return state

    async def step(self, state: WorkflowState, *, raw_idea: str = "") -> WorkflowState:
        working = state.model_copy(deep=True)
        if raw_idea:
            working.raw_idea = raw_idea

        if working.stage in TERMINAL_STAGES:
            return working
        if working.stage in PAUSABLE_GATES and working.pending_gate_id is not None:
            return working
        if working.stage not in {
            WorkflowStage.INIT,
            WorkflowStage.PLANNING,
            WorkflowStage.TASK_PLANNING,
        }:
            return working

        working = self._ensure_run_record(working)
        return await self._graph.run(working)

    def _approve_stage_artifacts(
        self,
        session: Session | None,
        state: WorkflowState,
        artifact_types: tuple[ArtifactType, ...],
    ) -> None:
        for art_type in artifact_types:
            art_id = state.artifact_ids.get(art_type.value)
            if art_id is not None and (
                self._artifact_service.get_artifact(session, art_id) is not None
            ):
                self._artifact_service.approve_artifact(session, art_id, approved=True)

    def _resolve_pending_gate(
        self,
        session: Session | None,
        gate_id: UUID | None,
        *,
        approved: bool,
        feedback: str | None,
    ) -> None:
        if gate_id is None:
            return
        gate = self._approval_manager.get_gate(session, gate_id)
        if gate is not None and gate.status == "pending":
            self._approval_manager.resolve_gate(
                session,
                gate_id=gate_id,
                approved=approved,
                feedback=feedback,
            )

    def escalate_high_risk(
        self,
        state: WorkflowState,
        *,
        reason: str,
        resume_stage: WorkflowStage | None = None,
        task_id: UUID | None = None,
    ) -> WorkflowState:
        """Pause workflow at ``GATE_HIGH_RISK`` unless already approved for resumption."""
        working = state.model_copy(deep=True)
        if working.high_risk_approved:
            working.high_risk_approved = False
            working.high_risk_reason = None
            working.resume_stage = None
            return working

        resolved_resume = resume_stage or working.stage
        working.resume_stage = resolved_resume
        working.high_risk_reason = reason
        working.high_risk_approved = False
        working.stage = WorkflowStage.GATE_HIGH_RISK

        if self._session_factory is not None:
            working = self._ensure_run_record(working)
            with session_scope(self._session_factory) as session:
                gate = self._approval_manager.ensure_pending_gate(
                    session,
                    project_id=working.project_id,
                    gate_type=GateType.HIGH_RISK,
                    task_id=task_id,
                )
                working.pending_gate_id = gate.id
                if self._audit_service is not None:
                    self._audit_service.record_event(
                        event_type="high_risk_escalation",
                        decision="require_approval",
                        reason=reason,
                        actor="workflow",
                        severity=AuditSeverity.HIGH,
                        project_id=working.project_id,
                        task_id=task_id,
                        details={"resume_stage": resolved_resume.value},
                        session=session,
                    )
                self._sync_run_status(session, working)
                self._persist_checkpoint(session, working)
            return working

        gate = self._approval_manager.ensure_pending_gate(
            None,
            project_id=working.project_id,
            gate_type=GateType.HIGH_RISK,
            task_id=task_id,
        )
        working.pending_gate_id = gate.id
        if self._audit_service is not None:
            self._audit_service.record_event(
                event_type="high_risk_escalation",
                decision="require_approval",
                reason=reason,
                actor="workflow",
                severity=AuditSeverity.HIGH,
                project_id=working.project_id,
                task_id=task_id,
                details={"resume_stage": resolved_resume.value},
            )
        self._persist_checkpoint(None, working)
        return working

    def apply_gate_decision(
        self, state: WorkflowState, *, approved: bool, feedback: str | None = None
    ) -> WorkflowState:
        working = state.model_copy(deep=True)
        gate_stage = working.stage
        gate_id = working.pending_gate_id
        working.pending_gate_id = None
        working.feedback = feedback

        if gate_stage == WorkflowStage.GATE_SPEC_ARCH:
            if approved:
                working.stage = WorkflowStage.TASK_PLANNING
            else:
                working.iteration_count += 1
                if working.iteration_count >= working.max_iterations:
                    working.stage = WorkflowStage.FAILED
                    working.last_error = (
                        f"Maximum workflow iterations ({working.max_iterations}) exceeded."
                    )
                else:
                    working.stage = WorkflowStage.PLANNING
        elif gate_stage == WorkflowStage.GATE_TASK_PLAN:
            if approved:
                working.stage = WorkflowStage.DISPATCH
            else:
                working.iteration_count += 1
                if working.iteration_count >= working.max_iterations:
                    working.stage = WorkflowStage.FAILED
                    working.last_error = (
                        f"Maximum workflow iterations ({working.max_iterations}) exceeded."
                    )
                else:
                    working.stage = WorkflowStage.TASK_PLANNING
        elif gate_stage == WorkflowStage.GATE_HIGH_RISK:
            if approved:
                working.stage = working.resume_stage or WorkflowStage.VERIFY
                working.high_risk_approved = True
                working.resume_stage = None
            else:
                working.iteration_count += 1
                if working.iteration_count >= working.max_iterations:
                    working.stage = WorkflowStage.FAILED
                    working.last_error = (
                        f"Maximum workflow iterations ({working.max_iterations}) exceeded."
                    )
                else:
                    working.stage = WorkflowStage.BLOCKED
                    working.last_error = (
                        feedback or working.high_risk_reason or "High-risk gate rejected."
                    )
        elif gate_stage == WorkflowStage.GATE_DELIVERY:
            if approved:
                working.stage = WorkflowStage.DELIVERED
            else:
                working.iteration_count += 1
                if working.iteration_count >= working.max_iterations:
                    working.stage = WorkflowStage.FAILED
                    working.last_error = (
                        f"Maximum workflow iterations ({working.max_iterations}) exceeded."
                    )
                else:
                    working.stage = WorkflowStage.DISPATCH

        if self._session_factory is not None:
            with session_scope(self._session_factory) as session:
                self._resolve_pending_gate(session, gate_id, approved=approved, feedback=feedback)
                if approved and gate_stage == WorkflowStage.GATE_SPEC_ARCH:
                    self._approve_stage_artifacts(
                        session,
                        working,
                        (ArtifactType.REQUIREMENTS, ArtifactType.SPEC),
                    )
                elif approved and gate_stage == WorkflowStage.GATE_TASK_PLAN:
                    self._approve_stage_artifacts(
                        session,
                        working,
                        (ArtifactType.ARCHITECTURE, ArtifactType.TASK_PLAN),
                    )
                self._sync_run_status(session, working)
                self._persist_checkpoint(session, working)
            return working

        self._resolve_pending_gate(None, gate_id, approved=approved, feedback=feedback)
        if approved and gate_stage == WorkflowStage.GATE_SPEC_ARCH:
            self._approve_stage_artifacts(
                None,
                working,
                (ArtifactType.REQUIREMENTS, ArtifactType.SPEC),
            )
        elif approved and gate_stage == WorkflowStage.GATE_TASK_PLAN:
            self._approve_stage_artifacts(
                None,
                working,
                (ArtifactType.ARCHITECTURE, ArtifactType.TASK_PLAN),
            )
        self._persist_checkpoint(None, working)
        return working
