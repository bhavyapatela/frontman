from collections import deque
from datetime import UTC, datetime

from pydantic import BaseModel

from frontman.agents.contracts import (
    AgentExecutionMetadata,
    AgentRole,
    AgentStatus,
    TaskDraft,
    TaskPlannerInput,
    TaskPlannerOutput,
)
from frontman.llm.contracts import LLMMessage, LLMRequest, MessageRole
from frontman.llm.provider import LLMProvider

__all__ = [
    "TaskDraft",
    "TaskPlannerAgent",
    "TaskPlannerInput",
    "TaskPlannerOutput",
    "_TaskPlanPayload",
    "validate_task_dag",
]


class _TaskPlanPayload(BaseModel):
    tasks: list[TaskDraft]


def validate_task_dag(tasks: list[TaskDraft]) -> list[str]:
    errors: list[str] = []
    seen_keys: set[str] = set()
    duplicate_keys: set[str] = set()
    unique_tasks: list[TaskDraft] = []

    for task in tasks:
        if task.key in seen_keys:
            if task.key not in duplicate_keys:
                duplicate_keys.add(task.key)
                errors.append(f"Duplicate task key: '{task.key}'")
            continue
        seen_keys.add(task.key)
        unique_tasks.append(task)

    dependents: dict[str, list[str]] = {task.key: [] for task in unique_tasks}
    in_degree: dict[str, int] = {task.key: 0 for task in unique_tasks}

    for task in unique_tasks:
        seen_deps: set[str] = set()
        for dep in task.depends_on:
            if dep == task.key:
                errors.append(f"Task '{task.key}' cannot depend on itself.")
                continue
            if dep not in seen_keys:
                errors.append(f"Task '{task.key}' depends on unknown task '{dep}'.")
                continue
            if dep in seen_deps:
                continue
            seen_deps.add(dep)
            dependents[dep].append(task.key)
            in_degree[task.key] += 1

    queue: deque[str] = deque(key for key, deg in in_degree.items() if deg == 0)
    visited = 0
    while queue:
        current = queue.popleft()
        visited += 1
        for child in dependents[current]:
            in_degree[child] -= 1
            if in_degree[child] == 0:
                queue.append(child)

    if visited < len(unique_tasks):
        cycle_keys = sorted(key for key, deg in in_degree.items() if deg > 0)
        errors.append(f"Dependency cycle detected involving tasks: {', '.join(cycle_keys)}")

    return errors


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
