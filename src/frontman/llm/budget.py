import importlib
import inspect
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from decimal import Decimal
from typing import Any, Protocol

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from frontman.db.models import Project, Task, TokenUsage
from frontman.llm.circuit_breaker import CircuitBreaker
from frontman.llm.contracts import LLMRequest, LLMResponse
from frontman.llm.cost import CostEstimator
from frontman.llm.errors import LLMProviderError
from frontman.llm.provider import LLMProvider


class TokenBudgetExceeded(LLMProviderError):
    def __init__(self, message: str, *, provider: str = "budget") -> None:
        super().__init__(message, provider=provider, retryable=False)


class TokenBudgetStore(Protocol):
    def reserve(
        self,
        *,
        project_id: uuid.UUID,
        task_id: uuid.UUID | None,
        estimated_tokens: int,
    ) -> uuid.UUID: ...

    def reconcile(
        self,
        *,
        reservation_id: uuid.UUID,
        actual_tokens: int,
        usage_estimated: bool,
    ) -> None: ...

    def release(self, *, reservation_id: uuid.UUID) -> None: ...


class TokenUsageRecorder(Protocol):
    def record(
        self,
        *,
        project_id: uuid.UUID,
        task_id: uuid.UUID | None,
        agent_role: str,
        provider: str,
        model: str,
        prompt_tokens: int,
        completion_tokens: int,
        cost_usd: Decimal | None,
        status: str,
    ) -> Any: ...


UsageRecorderLike = TokenUsageRecorder | Callable[..., Any]


def estimate_fallback_tokens(text: str) -> int:
    return max(1, len(text) // 4)


class BudgetedLLMClient:
    def __init__(
        self,
        provider: LLMProvider,
        store: TokenBudgetStore,
        *,
        cost_estimator: CostEstimator | None = None,
        usage_recorder: UsageRecorderLike | None = None,
        circuit_breaker: CircuitBreaker | None = None,
    ) -> None:
        self._provider = provider
        self._store = store
        self._cost_estimator = cost_estimator or CostEstimator()
        self._usage_recorder = usage_recorder
        self._circuit_breaker = circuit_breaker

    async def complete(
        self,
        request: LLMRequest,
        *,
        project_id: uuid.UUID,
        task_id: uuid.UUID | None = None,
    ) -> LLMResponse:
        resolved_task_id = task_id if task_id is not None else request.task_id
        agent_role = request.agent_role
        prompt_chars = sum(len(m.content) for m in request.messages)
        estimated = estimate_fallback_tokens("x" * prompt_chars) + request.max_tokens
        reservation_id = self._store.reserve(
            project_id=project_id,
            task_id=resolved_task_id,
            estimated_tokens=estimated,
        )
        try:
            if self._circuit_breaker is not None:
                response = await self._circuit_breaker.call(self._provider.complete, request)
            else:
                response = await self._provider.complete(request)
        except Exception:
            self._store.release(reservation_id=reservation_id)
            await self._record_usage_safely(
                project_id=project_id,
                task_id=resolved_task_id,
                agent_role=agent_role,
                provider=str(getattr(self._provider, "provider_name", "unknown")),
                model=request.model or str(getattr(self._provider, "_default_model", "unknown")),
                prompt_tokens=0,
                completion_tokens=0,
                cost_usd=Decimal("0.000000"),
                status="failed",
            )
            raise

        if response.prompt_tokens is not None and response.completion_tokens is not None:
            prompt_tokens = response.prompt_tokens
            completion_tokens = response.completion_tokens
            actual = prompt_tokens + completion_tokens
            usage_estimated = response.usage_estimated
        else:
            prompt_tokens = estimate_fallback_tokens("x" * prompt_chars)
            completion_tokens = estimate_fallback_tokens(response.content)
            actual = prompt_tokens + completion_tokens
            usage_estimated = True

        self._store.reconcile(
            reservation_id=reservation_id,
            actual_tokens=actual,
            usage_estimated=usage_estimated,
        )
        estimate = self._cost_estimator.estimate_cost(
            response.model,
            prompt_tokens,
            completion_tokens,
        )
        await self._emit_usage(
            project_id=project_id,
            task_id=resolved_task_id,
            agent_role=agent_role,
            provider=response.provider,
            model=response.model,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            cost_usd=estimate.cost_usd,
            status="succeeded",
        )
        return response

    async def _record_usage_safely(
        self,
        *,
        project_id: uuid.UUID,
        task_id: uuid.UUID | None,
        agent_role: str,
        provider: str,
        model: str,
        prompt_tokens: int,
        completion_tokens: int,
        cost_usd: Decimal | None,
        status: str,
    ) -> None:
        try:
            await self._emit_usage(
                project_id=project_id,
                task_id=task_id,
                agent_role=agent_role,
                provider=provider,
                model=model,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                cost_usd=cost_usd,
                status=status,
            )
        except Exception:
            return

    async def _emit_usage(
        self,
        *,
        project_id: uuid.UUID,
        task_id: uuid.UUID | None,
        agent_role: str,
        provider: str,
        model: str,
        prompt_tokens: int,
        completion_tokens: int,
        cost_usd: Decimal | None,
        status: str,
    ) -> None:
        if self._usage_recorder is None:
            return
        payload: dict[str, Any] = {
            "project_id": project_id,
            "task_id": task_id,
            "agent_role": agent_role,
            "provider": provider,
            "model": model,
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "cost_usd": cost_usd,
            "status": status,
        }
        if hasattr(self._usage_recorder, "record"):
            result = self._usage_recorder.record(**payload)
        else:
            result = self._usage_recorder(**payload)
        if inspect.isawaitable(result):
            await result


class SQLTokenBudgetStore:
    def __init__(
        self,
        session_factory: Callable[[], Any],
        *,
        reservation_model: type[Any] | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._reservation_model = reservation_model

    def _get_reservation_model(self) -> type[Any]:
        if self._reservation_model is not None:
            return self._reservation_model
        models_mod = importlib.import_module("frontman.db.models")
        model = getattr(models_mod, "TokenBudgetReservation", None)
        if not isinstance(model, type):
            raise RuntimeError("TokenBudgetReservation model is not defined in frontman.db.models.")
        self._reservation_model = model
        return model

    @contextmanager
    def _session_scope(self) -> Iterator[Session]:
        session_or_cm = self._session_factory()
        if hasattr(session_or_cm, "commit"):
            session: Session = session_or_cm
            try:
                yield session
                session.commit()
            except Exception:
                session.rollback()
                raise
            finally:
                session.close()
        else:
            with session_or_cm as managed_session:
                yield managed_session

    def reserve(
        self,
        *,
        project_id: uuid.UUID,
        task_id: uuid.UUID | None,
        estimated_tokens: int,
    ) -> uuid.UUID:
        if estimated_tokens < 0:
            raise ValueError("estimated_tokens must be >= 0.")

        reservation_cls = self._get_reservation_model()
        with self._session_scope() as session:
            project = session.scalar(
                select(Project).where(Project.id == project_id).with_for_update()
            )
            if project is None:
                raise TokenBudgetExceeded(f"Project {project_id} not found for budget reservation.")

            project_usage = int(
                session.scalar(
                    select(
                        func.coalesce(
                            func.sum(TokenUsage.prompt_tokens + TokenUsage.completion_tokens),
                            0,
                        )
                    ).where(TokenUsage.project_id == project_id)
                )
                or 0
            )
            project_reconciled = int(
                session.scalar(
                    select(func.coalesce(func.sum(reservation_cls.actual_tokens), 0)).where(
                        reservation_cls.project_id == project_id,
                        reservation_cls.status == "reconciled",
                    )
                )
                or 0
            )
            project_reserved = int(
                session.scalar(
                    select(func.coalesce(func.sum(reservation_cls.estimated_tokens), 0)).where(
                        reservation_cls.project_id == project_id,
                        reservation_cls.status == "reserved",
                    )
                )
                or 0
            )
            project_used = max(project_usage, project_reconciled)
            if project_used + project_reserved + estimated_tokens > project.token_budget:
                raise TokenBudgetExceeded(
                    f"Project {project_id} token budget exceeded "
                    f"({project_used + project_reserved + estimated_tokens} > "
                    f"{project.token_budget})."
                )

            if task_id is not None:
                task = session.scalar(select(Task).where(Task.id == task_id).with_for_update())
                if task is not None:
                    task_usage = int(
                        session.scalar(
                            select(
                                func.coalesce(
                                    func.sum(
                                        TokenUsage.prompt_tokens + TokenUsage.completion_tokens
                                    ),
                                    0,
                                )
                            ).where(TokenUsage.task_id == task_id)
                        )
                        or 0
                    )
                    task_reconciled = int(
                        session.scalar(
                            select(func.coalesce(func.sum(reservation_cls.actual_tokens), 0)).where(
                                reservation_cls.task_id == task_id,
                                reservation_cls.status == "reconciled",
                            )
                        )
                        or 0
                    )
                    task_reserved = int(
                        session.scalar(
                            select(
                                func.coalesce(func.sum(reservation_cls.estimated_tokens), 0)
                            ).where(
                                reservation_cls.task_id == task_id,
                                reservation_cls.status == "reserved",
                            )
                        )
                        or 0
                    )
                    task_used = max(task_usage, task_reconciled)
                    if task_used + task_reserved + estimated_tokens > task.token_budget:
                        raise TokenBudgetExceeded(
                            f"Task {task_id} token budget exceeded "
                            f"({task_used + task_reserved + estimated_tokens} > "
                            f"{task.token_budget})."
                        )

            reservation_id = uuid.uuid4()
            reservation = reservation_cls(
                id=reservation_id,
                project_id=project_id,
                task_id=task_id,
                estimated_tokens=estimated_tokens,
                actual_tokens=None,
                status="reserved",
            )
            session.add(reservation)
            session.flush()
            return reservation_id

    def reconcile(
        self,
        *,
        reservation_id: uuid.UUID,
        actual_tokens: int,
        usage_estimated: bool,
    ) -> None:
        if actual_tokens < 0:
            raise ValueError("actual_tokens must be >= 0.")
        _ = usage_estimated

        reservation_cls = self._get_reservation_model()
        with self._session_scope() as session:
            reservation = session.get(reservation_cls, reservation_id)
            if reservation is None or reservation.status != "reserved":
                return
            reservation.actual_tokens = actual_tokens
            reservation.status = "reconciled"
            session.flush()

    def release(self, *, reservation_id: uuid.UUID) -> None:
        reservation_cls = self._get_reservation_model()
        with self._session_scope() as session:
            reservation = session.get(reservation_cls, reservation_id)
            if reservation is None or reservation.status != "reserved":
                return
            reservation.status = "released"
            session.flush()
