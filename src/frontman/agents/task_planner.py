from datetime import UTC, datetime

from pydantic import BaseModel, Field

from frontman.agents.contracts import (
    AgentExecutionMetadata,
    AgentInput,
    AgentOutput,
    AgentRole,
    AgentStatus,
)
from frontman.llm.contracts import LLMMessage, LLMRequest, MessageRole
from frontman.llm.provider import LLMProvider


class TaskDraft(BaseModel):
    key: str = Field(min_length=1)
    title: str = Field(min_length=1)
    description: str = Field(min_length=1)
    acceptance_criteria: str = Field(min_length=1)
    depends_on: list[str] = Field(default_factory=list)


class TaskPlannerInput(AgentInput):
    feedback: str | None = None


class TaskPlannerOutput(AgentOutput):
    tasks: list[TaskDraft] = Field(default_factory=list)


class _TaskPlanPayload(BaseModel):
    tasks: list[TaskDraft]


class TaskPlannerAgent:
    def __init__(self, llm: LLMProvider) -> None:
        self._llm = llm

    async def run(self, agent_input: TaskPlannerInput) -> TaskPlannerOutput:
        started_at = datetime.now(UTC)
        prompt = f"Instructions: {agent_input.instructions}"
        if agent_input.feedback:
            prompt += f"\nFeedback: {agent_input.feedback}"

        response = await self._llm.complete(
            LLMRequest(
                messages=[
                    LLMMessage(
                        role=MessageRole.SYSTEM,
                        content=(
                            "You are FRONTMAN TaskPlanner. Return JSON matching _TaskPlanPayload."
                        ),
                    ),
                    LLMMessage(role=MessageRole.USER, content=prompt),
                ],
                response_schema=_TaskPlanPayload,
            )
        )
        assert isinstance(response.parsed, _TaskPlanPayload)
        return TaskPlannerOutput(
            status=AgentStatus.SUCCEEDED,
            metadata=AgentExecutionMetadata(
                agent_role=AgentRole.PLANNER,
                started_at=started_at,
                completed_at=datetime.now(UTC),
                model=response.model,
                prompt_tokens=response.prompt_tokens,
                completion_tokens=response.completion_tokens,
            ),
            tasks=response.parsed.tasks,
        )
