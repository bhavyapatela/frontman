from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Generic, TypeVar
from uuid import UUID

from pydantic import BaseModel, ValidationError

from frontman.agents.context import ContextManager
from frontman.agents.contracts import (
    AgentContext,
    AgentError,
    AgentExecutionMetadata,
    AgentRole,
    ErrorCategory,
)
from frontman.llm.budget import BudgetedLLMClient, TokenBudgetExceeded
from frontman.llm.contracts import LLMMessage, LLMRequest, LLMResponse
from frontman.llm.errors import (
    LLMInvalidResponseError,
    LLMProviderError,
    LLMTimeoutError,
)
from frontman.llm.provider import LLMProvider
from frontman.llm.structured import complete_with_repair
from frontman.workspace.manager import WorkspaceError

_TModel = TypeVar("_TModel", bound=BaseModel)


@dataclass(frozen=True)
class StructuredCallOutcome(Generic[_TModel]):
    parsed: _TModel | None
    response: LLMResponse | None
    metadata: AgentExecutionMetadata
    error: AgentError | None = None


class _ProjectScopedProvider:
    def __init__(
        self,
        client: BudgetedLLMClient,
        *,
        project_id: UUID,
        task_id: UUID | None,
    ) -> None:
        self._client = client
        self._project_id = project_id
        self._task_id = task_id

    async def complete(self, request: LLMRequest) -> LLMResponse:
        return await self._client.complete(
            request,
            project_id=self._project_id,
            task_id=self._task_id,
        )


class BaseAgent:
    def __init__(
        self,
        role: AgentRole,
        llm: LLMProvider | BudgetedLLMClient | None = None,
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

    def build_error(self, exc: Exception) -> AgentError:
        if isinstance(exc, TokenBudgetExceeded):
            return AgentError(
                category=ErrorCategory.TOKEN_LIMIT_EXHAUSTED,
                message=str(exc) or "Token budget exceeded.",
                recoverable=False,
                details={"provider": exc.provider},
            )
        if isinstance(exc, LLMTimeoutError):
            return AgentError(
                category=ErrorCategory.TIMEOUT,
                message=str(exc) or "LLM request timed out.",
                recoverable=True,
                details={"provider": exc.provider},
            )
        if isinstance(exc, LLMInvalidResponseError):
            return AgentError(
                category=ErrorCategory.INVALID_OUTPUT,
                message=str(exc) or "LLM returned invalid structured output.",
                recoverable=False,
                details={"provider": exc.provider},
            )
        if isinstance(exc, LLMProviderError):
            return AgentError(
                category=ErrorCategory.EXECUTION_FAILURE,
                message=str(exc) or "LLM provider call failed.",
                recoverable=exc.retryable,
                details={"provider": exc.provider},
            )
        if isinstance(exc, WorkspaceError):
            return AgentError(
                category=ErrorCategory.TOOL_FAILURE,
                message=str(exc) or "Workspace operation failed.",
                recoverable=False,
            )
        if isinstance(exc, ValidationError):
            return AgentError(
                category=ErrorCategory.INVALID_OUTPUT,
                message=str(exc) or "Schema validation failed.",
                recoverable=False,
            )
        return AgentError(
            category=ErrorCategory.EXECUTION_FAILURE,
            message=str(exc) or exc.__class__.__name__,
            recoverable=False,
        )

    def _resolve_provider(self, context: AgentContext) -> LLMProvider:
        if self._llm is None:
            raise RuntimeError(f"{self.__class__.__name__} was initialized without an LLMProvider.")
        if isinstance(self._llm, BudgetedLLMClient):
            return _ProjectScopedProvider(
                self._llm,
                project_id=context.project_id,
                task_id=context.task_id,
            )
        return self._llm

    async def invoke_structured(
        self,
        *,
        messages: list[LLMMessage],
        response_schema: type[_TModel],
        context: AgentContext,
        model: str | None = None,
        temperature: float = 0.2,
        max_tokens: int = 2048,
        max_repairs: int | None = None,
    ) -> StructuredCallOutcome[_TModel]:
        started_at = self.start_timer()
        metadata_payload: dict[str, str] = {"agent_role": self._role.value}
        if context.task_id is not None:
            metadata_payload["task_id"] = str(context.task_id)

        request = LLMRequest(
            messages=messages,
            model=model,
            temperature=temperature,
            max_tokens=max_tokens,
            response_schema=response_schema,
            metadata=metadata_payload,
        )
        repairs = self._max_repairs if max_repairs is None else max_repairs

        try:
            provider = self._resolve_provider(context)
            response = await complete_with_repair(provider, request, max_repairs=repairs)
        except Exception as exc:
            return StructuredCallOutcome(
                parsed=None,
                response=None,
                metadata=self.build_metadata(started_at),
                error=self.build_error(exc),
            )

        parsed = response.parsed
        if not isinstance(parsed, response_schema):
            err = AgentError(
                category=ErrorCategory.INVALID_OUTPUT,
                message=f"Expected parsed schema {response_schema.__name__}.",
                recoverable=False,
            )
            return StructuredCallOutcome(
                parsed=None,
                response=response,
                metadata=self.build_metadata(started_at, response),
                error=err,
            )

        return StructuredCallOutcome(
            parsed=parsed,
            response=response,
            metadata=self.build_metadata(started_at, response),
            error=None,
        )
