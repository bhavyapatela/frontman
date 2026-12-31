from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Generic, TypeVar

from pydantic import BaseModel

from frontman.agents.context import ContextManager
from frontman.agents.contracts import (
    AgentContext,
    AgentError,
    AgentExecutionMetadata,
    AgentRole,
)
from frontman.llm.contracts import LLMResponse
from frontman.llm.provider import LLMProvider

_TModel = TypeVar("_TModel", bound=BaseModel)


@dataclass(frozen=True)
class StructuredCallOutcome(Generic[_TModel]):
    parsed: _TModel | None
    response: LLMResponse | None
    metadata: AgentExecutionMetadata
    error: AgentError | None = None


class BaseAgent:
    def __init__(
        self,
        role: AgentRole,
        llm: LLMProvider | None = None,
        *,
        max_repairs: int = 1,
        context_manager: ContextManager | None = None,
    ) -> None:
        if max_repairs < 0:
            raise ValueError("max_repairs must be >= 0.")
        self._role = role
        self._llm = llm
        self._max_repairs = max_repairs
        self._context_manager = context_manager or ContextManager()

    @property
    def role(self) -> AgentRole:
        return self._role

    @property
    def context_manager(self) -> ContextManager:
        return self._context_manager

    def start_timer(self) -> datetime:
        return datetime.now(UTC)

    def build_metadata(
        self,
        started_at: datetime,
        response: LLMResponse | None = None,
    ) -> AgentExecutionMetadata:
        return AgentExecutionMetadata(
            agent_role=self._role,
            started_at=started_at,
            completed_at=datetime.now(UTC),
            model=response.model if response is not None else None,
            prompt_tokens=response.prompt_tokens if response is not None else None,
            completion_tokens=response.completion_tokens if response is not None else None,
        )

    def format_context(self, context: AgentContext, *, max_chars: int | None = None) -> str:
        return self._context_manager.format_context_for_prompt(context, max_chars=max_chars)
