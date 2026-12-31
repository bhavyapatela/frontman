from datetime import UTC, datetime

from pydantic import BaseModel

from frontman.agents.contracts import (
    AgentExecutionMetadata,
    AgentRole,
    AgentStatus,
    PlannerInput,
    PlannerOutput,
)
from frontman.llm.contracts import LLMMessage, LLMRequest, MessageRole
from frontman.llm.provider import LLMProvider


class _PlannerPayload(BaseModel):
    functional_requirements: list[str]
    non_functional_requirements: list[str]
    missing_information: list[str]
    assumptions: list[str]
    risks: list[str]


class PlannerAgent:
    def __init__(self, llm: LLMProvider) -> None:
        self._llm = llm

    async def run(self, agent_input: PlannerInput) -> PlannerOutput:
        started_at = datetime.now(UTC)
        prompt = f"Idea: {agent_input.raw_idea}\nInstructions: {agent_input.instructions}"
        if agent_input.feedback:
            prompt += f"\nFeedback: {agent_input.feedback}"

        response = await self._llm.complete(
            LLMRequest(
                messages=[
                    LLMMessage(
                        role=MessageRole.SYSTEM,
                        content="You are FRONTMAN Planner. Return JSON matching _PlannerPayload.",
                    ),
                    LLMMessage(role=MessageRole.USER, content=prompt),
                ],
                response_schema=_PlannerPayload,
            )
        )
        assert isinstance(response.parsed, _PlannerPayload)
        return PlannerOutput(
            status=AgentStatus.SUCCEEDED,
            metadata=AgentExecutionMetadata(
                agent_role=AgentRole.PLANNER,
                started_at=started_at,
                completed_at=datetime.now(UTC),
                model=response.model,
                prompt_tokens=response.prompt_tokens,
                completion_tokens=response.completion_tokens,
            ),
            functional_requirements=response.parsed.functional_requirements,
            non_functional_requirements=response.parsed.non_functional_requirements,
            missing_information=response.parsed.missing_information,
            assumptions=response.parsed.assumptions,
            risks=response.parsed.risks,
        )
