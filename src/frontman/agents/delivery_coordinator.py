from uuid import UUID

from pydantic import BaseModel, Field

from frontman.agents.base import BaseAgent
from frontman.agents.context import ContextManager
from frontman.agents.contracts import (
    AgentRole,
    AgentStatus,
    ArtifactReference,
    DeliveryReportInput,
    DeliveryReportOutput,
    VerificationDecision,
)
from frontman.llm.budget import BudgetedLLMClient
from frontman.llm.contracts import LLMMessage, MessageRole
from frontman.llm.provider import LLMProvider


class _DeliveryPayload(BaseModel):
    summary: str = ""
    highlights: list[str] = Field(default_factory=list)
    recommendations: list[str] = Field(default_factory=list)
    release_notes: str = ""


def _dedupe_artifacts(
    *groups: list[ArtifactReference],
) -> list[ArtifactReference]:
    seen: set[UUID] = set()
    merged: list[ArtifactReference] = []
    for group in groups:
        for ref in group:
            if ref.artifact_id in seen:
                continue
            seen.add(ref.artifact_id)
            merged.append(ref)
    return merged


class DeliveryCoordinatorAgent(BaseAgent):
    def __init__(
        self,
        llm: LLMProvider | BudgetedLLMClient | None = None,
        *,
        max_repairs: int = 1,
        context_manager: ContextManager | None = None,
    ) -> None:
        super().__init__(
            AgentRole.DELIVERY_COORDINATOR,
            llm,
            max_repairs=max_repairs,
            context_manager=context_manager,
        )

    async def run(self, agent_input: DeliveryReportInput) -> DeliveryReportOutput:
        started_at = self.start_timer()
        all_artifacts = _dedupe_artifacts(
            agent_input.context.artifact_refs,
            agent_input.artifacts,
            agent_input.verification_evidence,
        )
        total_tasks = agent_input.total_tasks or len(agent_input.task_results)
        if agent_input.total_tasks > 0 or agent_input.completed_tasks > 0:
            completed_tasks = agent_input.completed_tasks
        else:
            completed_tasks = sum(
                1
                for item in agent_input.task_results
                if str(item.get("status", "")).lower() == "completed"
            )

        tasks_ok = (
            completed_tasks == total_tasks
            if total_tasks > 0
            else not any(
                str(item.get("status", "")).lower() in {"failed", "blocked"}
                for item in agent_input.task_results
            )
        )
        verification_ok = (
            agent_input.verification_decision == VerificationDecision.PASS
            if agent_input.verification_decision is not None
            else True
        )
        security_ok = (
            agent_input.security_review.decision == VerificationDecision.PASS
            if agent_input.security_review is not None
            else True
        )
        release_ready = tasks_ok and verification_ok and security_ok

        blocking_recommendations: list[str] = []
        if not tasks_ok:
            blocking_recommendations.append(
                f"Complete remaining tasks ({completed_tasks}/{total_tasks} completed)."
            )
        if not verification_ok:
            blocking_recommendations.append(
                "Resolve verification failures and obtain passing VerificationRunner evidence."
            )
        if not security_ok:
            blocking_recommendations.append(
                "Resolve critical/high security findings before delivery approval."
            )

        if self._llm is not None:
            verification_label = (
                agent_input.verification_decision.value
                if agent_input.verification_decision is not None
                else "N/A"
            )
            security_label = (
                agent_input.security_review.decision.value
                if agent_input.security_review is not None
                else "N/A"
            )
            prompt_parts = [
                f"Project: {agent_input.project_name or str(agent_input.context.project_id)}",
                f"Idea: {agent_input.raw_idea or 'N/A'}",
                f"Instructions: {agent_input.instructions}",
                f"Tasks Completed: {completed_tasks}/{total_tasks}",
                f"Artifacts: {len(all_artifacts)}",
                f"Verification Decision: {verification_label}",
                f"Security Decision: {security_label}",
                f"Total Tokens: {agent_input.total_tokens}",
                f"Estimated Cost USD: {agent_input.estimated_cost_usd}",
                f"Release Ready: {release_ready}",
            ]
            context_block = self.format_context(agent_input.context)
            if context_block:
                prompt_parts.append(context_block)

            outcome = await self.invoke_structured(
                messages=[
                    LLMMessage(
                        role=MessageRole.SYSTEM,
                        content=(
                            "You are FRONTMAN DeliveryCoordinator. "
                            "Return JSON matching _DeliveryPayload."
                        ),
                    ),
                    LLMMessage(role=MessageRole.USER, content="\n".join(prompt_parts)),
                ],
                response_schema=_DeliveryPayload,
                context=agent_input.context,
            )
            if outcome.error is not None or outcome.parsed is None:
                return DeliveryReportOutput(
                    status=AgentStatus.FAILED,
                    metadata=outcome.metadata,
                    errors=[outcome.error] if outcome.error is not None else [],
                    release_ready=False,
                    artifact_refs=all_artifacts,
                    total_tasks=total_tasks,
                    completed_tasks=completed_tasks,
                    total_tokens=agent_input.total_tokens,
                    estimated_cost_usd=agent_input.estimated_cost_usd,
                )

            parsed = outcome.parsed
            recommendations = list(parsed.recommendations)
            for rec in blocking_recommendations:
                if rec not in recommendations:
                    recommendations.append(rec)
            highlights = list(parsed.highlights)
            if parsed.release_notes and parsed.release_notes not in highlights:
                highlights.append(parsed.release_notes)

            return DeliveryReportOutput(
                status=AgentStatus.SUCCEEDED,
                metadata=outcome.metadata,
                summary=parsed.summary,
                highlights=highlights,
                recommendations=recommendations,
                release_ready=release_ready,
                artifact_refs=all_artifacts,
                total_tasks=total_tasks,
                completed_tasks=completed_tasks,
                total_tokens=agent_input.total_tokens,
                estimated_cost_usd=agent_input.estimated_cost_usd,
            )

        project_label = agent_input.project_name or str(agent_input.context.project_id)
        summary = (
            f"Delivery report for {project_label}: "
            f"{completed_tasks}/{total_tasks} tasks completed, "
            f"{len(all_artifacts)} artifact(s) recorded, "
            f"{agent_input.total_tokens} tokens (${agent_input.estimated_cost_usd:.6f} USD). "
            f"Release ready: {'yes' if release_ready else 'no'}."
        )
        highlights = [
            f"{ref.artifact_type.value} v{ref.version} ({ref.checksum})" for ref in all_artifacts
        ]
        if agent_input.verification_decision is not None:
            highlights.append(f"Verification decision: {agent_input.verification_decision.value}")
        if agent_input.security_review is not None:
            highlights.append(
                f"Security review: {agent_input.security_review.decision.value} "
                f"({len(agent_input.security_review.findings)} finding(s))"
            )

        recommendations = (
            list(blocking_recommendations)
            if blocking_recommendations
            else ["Ready for final delivery gate approval and merge to main."]
        )

        return DeliveryReportOutput(
            status=AgentStatus.SUCCEEDED,
            metadata=self.build_metadata(started_at),
            summary=summary,
            highlights=highlights,
            recommendations=recommendations,
            release_ready=release_ready,
            artifact_refs=all_artifacts,
            total_tasks=total_tasks,
            completed_tasks=completed_tasks,
            total_tokens=agent_input.total_tokens,
            estimated_cost_usd=agent_input.estimated_cost_usd,
        )
