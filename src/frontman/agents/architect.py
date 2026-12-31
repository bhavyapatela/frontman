from datetime import UTC, datetime

from pydantic import BaseModel

from frontman.agents.contracts import (
    AgentExecutionMetadata,
    AgentRole,
    AgentStatus,
    ArchitectInput,
    ArchitectOutput,
)
from frontman.llm.contracts import LLMMessage, LLMRequest, MessageRole
from frontman.llm.provider import LLMProvider


class _ArchitectPayload(BaseModel):
    components: list[str]
    interfaces: list[str]
    data_flows: list[str]
    technology_tradeoffs: list[str]
    architectural_risks: list[str]


class ArchitectAgent:
    def __init__(self, llm: LLMProvider) -> None:
        self._llm = llm

    async def run(self, agent_input: ArchitectInput) -> ArchitectOutput:
        started_at = datetime.now(UTC)
        prompt = (
            f"Instructions: {agent_input.instructions}\n"
            f"Constraints: {', '.join(agent_input.constraints)}"
        )
        if agent_input.feedback:
            prompt += f"\nFeedback: {agent_input.feedback}"

        response = await self._llm.complete(
            LLMRequest(
                messages=[
                    LLMMessage(
                        role=MessageRole.SYSTEM,
                        content=(
                            "You are FRONTMAN Architect. Return JSON matching _ArchitectPayload."
                        ),
                    ),
                    LLMMessage(role=MessageRole.USER, content=prompt),
                ],
                response_schema=_ArchitectPayload,
            )
        )
        assert isinstance(response.parsed, _ArchitectPayload)
        return ArchitectOutput(
            status=AgentStatus.SUCCEEDED,
            metadata=AgentExecutionMetadata(
                agent_role=AgentRole.ARCHITECT,
                started_at=started_at,
                completed_at=datetime.now(UTC),
                model=response.model,
                prompt_tokens=response.prompt_tokens,
                completion_tokens=response.completion_tokens,
            ),
            components=response.parsed.components,
            interfaces=response.parsed.interfaces,
            data_flows=response.parsed.data_flows,
            technology_tradeoffs=response.parsed.technology_tradeoffs,
            architectural_risks=response.parsed.architectural_risks,
        )
