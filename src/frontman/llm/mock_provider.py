import json
from collections import deque
from collections.abc import Mapping, Sequence
from typing import Any

from pydantic import BaseModel, ValidationError

from frontman.llm.contracts import LLMRequest, LLMResponse

MockOutcome = LLMResponse | BaseModel | dict[str, Any] | str | Exception


class DeterministicMockProvider:
    provider_name = "mock"

    def __init__(
        self,
        *,
        responses: Sequence[MockOutcome] | None = None,
        scenario_responses: Mapping[str, Sequence[MockOutcome]] | None = None,
        default_model: str = "mock-deterministic",
    ) -> None:
        self._default_model = default_model
        self._queue: deque[MockOutcome] = deque(responses or ())
        self._schema_queues: dict[str, deque[MockOutcome]] = {
            name: deque(items) for name, items in (scenario_responses or {}).items()
        }
        self.requests: list[LLMRequest] = []

    def enqueue(self, *outcomes: MockOutcome) -> None:
        self._queue.extend(outcomes)

    def enqueue_for_schema(self, schema_name: str, *outcomes: MockOutcome) -> None:
        queue = self._schema_queues.setdefault(schema_name, deque())
        queue.extend(outcomes)

    def fail_next(self, exc: Exception, count: int = 1) -> None:
        if count < 1:
            raise ValueError("count must be >= 1.")
        for _ in range(count):
            self._queue.append(exc)

    async def complete(self, request: LLMRequest) -> LLMResponse:
        self.requests.append(request)
        model = request.model or self._default_model

        outcome = self._pop_outcome(request.response_schema)
        if outcome is not None:
            return self._resolve_outcome(outcome, model=model, request=request)

        content, parsed = self._synthesize_default(request)
        return self._build_response(
            content=content,
            parsed=parsed,
            model=model,
            request=request,
        )

    def _pop_outcome(self, schema: type[BaseModel] | None) -> MockOutcome | None:
        if schema is not None:
            schema_queue = self._schema_queues.get(schema.__name__)
            if schema_queue:
                return schema_queue.popleft()
        if self._queue:
            return self._queue.popleft()
        return None

    def _resolve_outcome(
        self,
        outcome: MockOutcome,
        *,
        model: str,
        request: LLMRequest,
    ) -> LLMResponse:
        if isinstance(outcome, Exception):
            raise outcome
        if isinstance(outcome, LLMResponse):
            return outcome
        if isinstance(outcome, BaseModel):
            parsed: BaseModel | None = outcome
            content = outcome.model_dump_json()
            if request.response_schema is not None and not isinstance(
                outcome, request.response_schema
            ):
                parsed = request.response_schema.model_validate(outcome.model_dump())
            return self._build_response(
                content=content,
                parsed=parsed,
                model=model,
                request=request,
            )
        if isinstance(outcome, dict):
            content = json.dumps(outcome)
            parsed_dict: BaseModel | None = None
            if request.response_schema is not None:
                parsed_dict = request.response_schema.model_validate(outcome)
            return self._build_response(
                content=content,
                parsed=parsed_dict,
                model=model,
                request=request,
            )

        parsed_str: BaseModel | None = None
        if request.response_schema is not None:
            try:
                parsed_str = request.response_schema.model_validate_json(outcome)
            except ValidationError:
                parsed_str = None
        return self._build_response(
            content=outcome,
            parsed=parsed_str,
            model=model,
            request=request,
        )

    def _synthesize_default(self, request: LLMRequest) -> tuple[str, BaseModel | None]:
        if request.response_schema is not None:
            payload = {"status": "ok"}
            parsed = request.response_schema.model_validate(payload)
            return parsed.model_dump_json(), parsed

        last_user = ""
        for message in reversed(request.messages):
            if message.role.value == "user":
                last_user = message.content
                break
        if not last_user:
            last_user = request.messages[-1].content
        return f"[mock] {last_user[:160]}", None

    def _build_response(
        self,
        *,
        content: str,
        parsed: BaseModel | None,
        model: str,
        request: LLMRequest,
    ) -> LLMResponse:
        prompt_chars = sum(len(m.content) for m in request.messages)
        prompt_tokens = max(1, prompt_chars // 4)
        completion_tokens = max(1, len(content) // 4)
        return LLMResponse(
            content=content,
            parsed=parsed,
            provider=self.provider_name,
            model=model,
            finish_reason="stop",
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=prompt_tokens + completion_tokens,
            usage_estimated=False,
            metadata=dict(request.metadata),
        )
