from pydantic import BaseModel

from frontman.agents.base import BaseAgent
from frontman.agents.context import ContextManager
from frontman.agents.contracts import (
    AgentRole,
    AgentStatus,
    ArchitectInput,
    ArchitectOutput,
)
from frontman.llm.budget import BudgetedLLMClient
from frontman.llm.contracts import LLMMessage, MessageRole
from frontman.llm.provider import LLMProvider


class _ArchitectPayload(BaseModel):
    components: list[str]
    interfaces: list[str]
    data_flows: list[str]
    technology_tradeoffs: list[str]
    architectural_risks: list[str]


class ArchitectAgent(BaseAgent):
    def __init__(
        self,
        llm: LLMProvider | BudgetedLLMClient,
        *,
        max_repairs: int = 1,
        context_manager: ContextManager | None = None,
    ) -> None:
        super().__init__(
            AgentRole.ARCHITECT,
            llm,
            max_repairs=max_repairs,
            context_manager=context_manager,
        )

    async def run(self, agent_input: ArchitectInput) -> ArchitectOutput:
        constraints_text = ", ".join(agent_input.constraints) if agent_input.constraints else "None"
        prompt_parts = [
            f"Instructions: {agent_input.instructions}",
            f"Constraints: {constraints_text}",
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
                    content="You are FRONTMAN Architect. Return JSON matching _ArchitectPayload.",
                ),
                LLMMessage(role=MessageRole.USER, content="\n".join(prompt_parts)),
            ],
            response_schema=_ArchitectPayload,
            context=agent_input.context,
        )
        if outcome.error is not None or outcome.parsed is None:
            return ArchitectOutput(
                status=AgentStatus.FAILED,
                metadata=outcome.metadata,
                errors=[outcome.error] if outcome.error is not None else [],
            )

        parsed = outcome.parsed
        return ArchitectOutput(
            status=AgentStatus.SUCCEEDED,
            metadata=outcome.metadata,
            components=parsed.components,
            interfaces=parsed.interfaces,
            data_flows=parsed.data_flows,
            technology_tradeoffs=parsed.technology_tradeoffs,
            architectural_risks=parsed.architectural_risks,
        )
