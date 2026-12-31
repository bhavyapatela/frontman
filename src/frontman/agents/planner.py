from pydantic import BaseModel, Field

from frontman.agents.base import BaseAgent
from frontman.agents.context import ContextManager
from frontman.agents.contracts import (
    AgentRole,
    AgentStatus,
    PlannerInput,
    PlannerOutput,
)
from frontman.llm.budget import BudgetedLLMClient
from frontman.llm.contracts import LLMMessage, MessageRole
from frontman.llm.provider import LLMProvider


class _PlannerPayload(BaseModel):
    functional_requirements: list[str]
    non_functional_requirements: list[str]
    missing_information: list[str]
    assumptions: list[str]
    risks: list[str]
    spec_summary: str = ""
    requires_input: bool = False
    blocking_missing_information: list[str] = Field(default_factory=list)


def _synthesize_spec_summary(raw_idea: str, payload: _PlannerPayload) -> str:
    if payload.spec_summary.strip():
        return payload.spec_summary.strip()
    top_reqs = "; ".join(req.strip() for req in payload.functional_requirements[:3] if req.strip())
    if top_reqs:
        return f"Specification for {raw_idea.strip()}: {top_reqs}"
    return f"Specification for {raw_idea.strip()}"


class PlannerAgent(BaseAgent):
    def __init__(
        self,
        llm: LLMProvider | BudgetedLLMClient,
        *,
        max_repairs: int = 1,
        context_manager: ContextManager | None = None,
    ) -> None:
        super().__init__(
            AgentRole.PLANNER,
            llm,
            max_repairs=max_repairs,
            context_manager=context_manager,
        )

    async def run(self, agent_input: PlannerInput) -> PlannerOutput:
        prompt_parts = [
            f"Idea: {agent_input.raw_idea}",
            f"Instructions: {agent_input.instructions}",
        ]
        if agent_input.feedback:
            prompt_parts.append(f"Feedback: {agent_input.feedback}")
        context_block = self.format_context(agent_input.context)
        if context_block:
            prompt_parts.append(context_block)

        outcome = await self.invoke_structured(
            messages=[
                LLMMessage(
                    role=MessageRole.SYSTEM,
                    content="You are FRONTMAN Planner. Return JSON matching _PlannerPayload.",
                ),
                LLMMessage(role=MessageRole.USER, content="\n".join(prompt_parts)),
            ],
            response_schema=_PlannerPayload,
            context=agent_input.context,
        )
        if outcome.error is not None or outcome.parsed is None:
            return PlannerOutput(
                status=AgentStatus.FAILED,
                metadata=outcome.metadata,
                errors=[outcome.error] if outcome.error is not None else [],
            )

        parsed = outcome.parsed
        combined_missing = list(parsed.missing_information)
        for item in parsed.blocking_missing_information:
            if item not in combined_missing:
                combined_missing.append(item)

        needs_input = (
            parsed.requires_input
            or bool(parsed.blocking_missing_information)
            or (agent_input.require_clarification and bool(combined_missing))
        )
        status = AgentStatus.NEEDS_INPUT if needs_input else AgentStatus.SUCCEEDED
        return PlannerOutput(
            status=status,
            metadata=outcome.metadata,
            functional_requirements=parsed.functional_requirements,
            non_functional_requirements=parsed.non_functional_requirements,
            missing_information=combined_missing,
            assumptions=parsed.assumptions,
            risks=parsed.risks,
            spec_summary=_synthesize_spec_summary(agent_input.raw_idea, parsed),
        )
