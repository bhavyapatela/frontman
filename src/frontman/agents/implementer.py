from datetime import UTC, datetime

from pydantic import BaseModel

from frontman.agents.contracts import (
    AgentExecutionMetadata,
    AgentRole,
    AgentStatus,
    ImplementerInput,
    ImplementerOutput,
)
from frontman.llm.contracts import LLMMessage, LLMRequest, MessageRole
from frontman.llm.provider import LLMProvider


class _ImplementerPayload(BaseModel):
    changed_files: list[str]
    summary: str
    blockers: list[str]


class ImplementerAgent:
    def __init__(self, llm: LLMProvider) -> None:
        self._llm = llm

    async def run(self, agent_input: ImplementerInput) -> ImplementerOutput:
        started_at = datetime.now(UTC)
        criteria = "\n".join(f"- {c.id}: {c.description}" for c in agent_input.acceptance_criteria)
        prompt = (
            f"Task: {agent_input.task_id}\n"
            f"Worktree: {agent_input.worktree_path}\n"
            f"Instructions: {agent_input.instructions}\n"
            f"Acceptance Criteria:\n{criteria}"
        )
        response = await self._llm.complete(
            LLMRequest(
                messages=[
                    LLMMessage(
                        role=MessageRole.SYSTEM,
                        content=(
                            "You are FRONTMAN Implementer. "
                            "Return JSON matching _ImplementerPayload."
                        ),
                    ),
                    LLMMessage(role=MessageRole.USER, content=prompt),
                ],
                response_schema=_ImplementerPayload,
            )
        )
        assert isinstance(response.parsed, _ImplementerPayload)
        status = AgentStatus.BLOCKED if response.parsed.blockers else AgentStatus.SUCCEEDED
        return ImplementerOutput(
            status=status,
            metadata=AgentExecutionMetadata(
                agent_role=AgentRole.IMPLEMENTER,
                started_at=started_at,
                completed_at=datetime.now(UTC),
                model=response.model,
                prompt_tokens=response.prompt_tokens,
                completion_tokens=response.completion_tokens,
            ),
            changed_files=response.parsed.changed_files,
            summary=response.parsed.summary,
            blockers=response.parsed.blockers,
        )
