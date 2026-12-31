from collections import deque

from pydantic import BaseModel

from frontman.agents.base import BaseAgent
from frontman.agents.context import ContextManager
from frontman.agents.contracts import (
    AgentError,
    AgentRole,
    AgentStatus,
    ErrorCategory,
    TaskDraft,
    TaskPlannerInput,
    TaskPlannerOutput,
)
from frontman.llm.budget import BudgetedLLMClient
from frontman.llm.contracts import LLMMessage, MessageRole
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


class TaskPlannerAgent(BaseAgent):
    def __init__(
        self,
        llm: LLMProvider | BudgetedLLMClient,
        *,
        max_repairs: int = 1,
        context_manager: ContextManager | None = None,
    ) -> None:
        super().__init__(
            AgentRole.TASK_PLANNER,
            llm,
            max_repairs=max_repairs,
            context_manager=context_manager,
        )

    async def run(self, agent_input: TaskPlannerInput) -> TaskPlannerOutput:
        prompt_parts = [f"Instructions: {agent_input.instructions}"]
        if agent_input.feedback:
            prompt_parts.append(f"Feedback: {agent_input.feedback}")
        context_block = self.format_context(agent_input.context)
        if context_block:
            prompt_parts.append(context_block)

        outcome = await self.invoke_structured(
            messages=[
                LLMMessage(
                    role=MessageRole.SYSTEM,
                    content="You are FRONTMAN TaskPlanner. Return JSON matching _TaskPlanPayload.",
                ),
                LLMMessage(role=MessageRole.USER, content="\n".join(prompt_parts)),
            ],
            response_schema=_TaskPlanPayload,
            context=agent_input.context,
        )
        if outcome.error is not None or outcome.parsed is None:
            return TaskPlannerOutput(
                status=AgentStatus.FAILED,
                metadata=outcome.metadata,
                errors=[outcome.error] if outcome.error is not None else [],
            )

        tasks = outcome.parsed.tasks
        dag_errors = validate_task_dag(tasks)
        if dag_errors:
            return TaskPlannerOutput(
                status=AgentStatus.FAILED,
                metadata=outcome.metadata,
                errors=[
                    AgentError(
                        category=ErrorCategory.INVALID_OUTPUT,
                        message="; ".join(dag_errors),
                        recoverable=True,
                        details={"dag_errors": dag_errors},
                    )
                ],
                tasks=tasks,
            )

        return TaskPlannerOutput(
            status=AgentStatus.SUCCEEDED,
            metadata=outcome.metadata,
            tasks=tasks,
        )
