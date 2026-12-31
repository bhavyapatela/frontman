from types import SimpleNamespace
from typing import Any

import groq
import httpx
import pytest
from pydantic import BaseModel, SecretStr

from frontman.llm import (
    CircuitBreaker,
    CircuitBreakerOpenError,
    CircuitState,
    GroqAdapter,
    LLMAuthError,
    LLMInvalidRequestError,
    LLMInvalidResponseError,
    LLMMessage,
    LLMProvider,
    LLMRateLimitError,
    LLMRequest,
    LLMServerError,
    LLMTimeoutError,
    MessageRole,
)


class _SampleSchema(BaseModel):
    answer: str
    score: int


def _make_completion(
    content: str = "hello",
    *,
    model: str = "llama-3.3-70b-versatile",
    finish_reason: str = "stop",
    prompt_tokens: int | None = 10,
    completion_tokens: int | None = 5,
    total_tokens: int | None = 15,
    include_usage: bool = True,
) -> SimpleNamespace:
    usage = (
        SimpleNamespace(
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=total_tokens,
        )
        if include_usage
        else None
    )
    return SimpleNamespace(
        model=model,
        choices=[
            SimpleNamespace(
                message=SimpleNamespace(content=content),
                finish_reason=finish_reason,
            )
        ],
        usage=usage,
    )


def _make_status_error(
    cls: type[groq.APIStatusError],
    status_code: int,
    headers: dict[str, str] | None = None,
) -> groq.APIStatusError:
    req = httpx.Request("POST", "https://api.groq.com/openai/v1/chat/completions")
    resp = httpx.Response(status_code, headers=headers or {}, request=req)
    return cls("error", response=resp, body=None)


class _FakeCompletions:
    def __init__(self, outcomes: list[Any]) -> None:
        self._outcomes = list(outcomes)
        self.calls: list[dict[str, Any]] = []

    async def create(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        outcome = self._outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def _make_client(outcomes: list[Any]) -> tuple[Any, _FakeCompletions]:
    completions = _FakeCompletions(outcomes)
    client = SimpleNamespace(chat=SimpleNamespace(completions=completions))
    return client, completions


def _base_request(**overrides: Any) -> LLMRequest:
    data: dict[str, Any] = {
        "messages": [
            LLMMessage(role=MessageRole.SYSTEM, content="sys"),
            LLMMessage(role=MessageRole.USER, content="hi"),
        ],
    }
    data.update(overrides)
    return LLMRequest(**data)


@pytest.mark.asyncio
async def test_groq_adapter_satisfies_protocol_and_normalizes_response() -> None:
    client, completions = _make_client([_make_completion("world")])
    adapter: LLMProvider = GroqAdapter(
        api_key=SecretStr("secret-key"),
        client=client,
    )

    resp = await adapter.complete(_base_request(model="custom-model", metadata={"task": "t1"}))
    assert resp.content == "world"
    assert resp.provider == "groq"
    assert resp.prompt_tokens == 10
    assert resp.completion_tokens == 5
    assert resp.total_tokens == 15
    assert resp.usage_estimated is False
    assert resp.metadata == {"task": "t1"}
    assert completions.calls[0]["model"] == "custom-model"


@pytest.mark.asyncio
async def test_missing_usage_marks_usage_estimated() -> None:
    client, _ = _make_client([_make_completion("ok", include_usage=False)])
    adapter = GroqAdapter(api_key=SecretStr("secret-key"), client=client)

    resp = await adapter.complete(_base_request())
    assert resp.prompt_tokens is None
    assert resp.usage_estimated is True


@pytest.mark.asyncio
async def test_auth_error_is_not_retried_and_hides_secret() -> None:
    err = _make_status_error(groq.AuthenticationError, 401)
    client, completions = _make_client([err])
    adapter = GroqAdapter(api_key=SecretStr("super-secret-xyz"), client=client)

    with pytest.raises(LLMAuthError) as exc_info:
        await adapter.complete(_base_request())

    assert len(completions.calls) == 1
    assert "super-secret-xyz" not in str(exc_info.value)


@pytest.mark.asyncio
async def test_rate_limit_retries_with_retry_after_then_succeeds() -> None:
    err = _make_status_error(groq.RateLimitError, 429, headers={"Retry-After": "1.5"})
    client, completions = _make_client([err, _make_completion("recovered")])
    sleeps: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    adapter = GroqAdapter(
        api_key=SecretStr("secret-key"),
        max_retries=2,
        client=client,
        sleep_fn=fake_sleep,
    )

    resp = await adapter.complete(_base_request())
    assert resp.content == "recovered"
    assert len(completions.calls) == 2
    assert sleeps == [1.5]


@pytest.mark.asyncio
async def test_rate_limit_exhausts_retries() -> None:
    err = _make_status_error(groq.RateLimitError, 429)
    client, completions = _make_client([err, err, err])
    sleeps: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    adapter = GroqAdapter(
        api_key=SecretStr("secret-key"),
        max_retries=2,
        base_backoff_seconds=0.1,
        client=client,
        sleep_fn=fake_sleep,
    )

    with pytest.raises(LLMRateLimitError):
        await adapter.complete(_base_request())

    assert len(completions.calls) == 3
    assert len(sleeps) == 2


@pytest.mark.asyncio
async def test_timeout_retries_then_raises() -> None:
    req = httpx.Request("POST", "https://api.groq.com/openai/v1/chat/completions")
    err = groq.APITimeoutError(request=req)
    client, completions = _make_client([err, err])

    async def fake_sleep(_: float) -> None:
        return None

    adapter = GroqAdapter(
        api_key=SecretStr("secret-key"),
        max_retries=1,
        client=client,
        sleep_fn=fake_sleep,
    )

    with pytest.raises(LLMTimeoutError):
        await adapter.complete(_base_request())

    assert len(completions.calls) == 2


@pytest.mark.asyncio
async def test_structured_output_validates_and_rejects_invalid_json() -> None:
    client, _ = _make_client([_make_completion('{"answer": "yes", "score": 9}')])
    adapter = GroqAdapter(api_key=SecretStr("secret-key"), client=client)

    resp = await adapter.complete(_base_request(response_schema=_SampleSchema))
    assert isinstance(resp.parsed, _SampleSchema)
    assert resp.parsed.score == 9

    bad_client, bad_completions = _make_client([_make_completion("not json")])
    bad_adapter = GroqAdapter(api_key=SecretStr("secret-key"), client=bad_client)

    with pytest.raises(LLMInvalidResponseError):
        await bad_adapter.complete(_base_request(response_schema=_SampleSchema))
    assert len(bad_completions.calls) == 1


@pytest.mark.asyncio
async def test_structured_output_strips_markdown_code_fences_in_single_call() -> None:
    fenced = 'Here is the result:\n```json\n{"answer": "ok", "score": 7}\n```'
    client, completions = _make_client([_make_completion(fenced)])
    adapter = GroqAdapter(api_key=SecretStr("secret-key"), client=client)

    resp = await adapter.complete(_base_request(response_schema=_SampleSchema))
    assert len(completions.calls) == 1
    assert isinstance(resp.parsed, _SampleSchema)
    assert resp.parsed.answer == "ok"
    assert resp.parsed.score == 7


@pytest.mark.asyncio
async def test_groq_adapter_trips_circuit_breaker_and_fails_fast() -> None:
    now = 100.0

    def clock() -> float:
        return now

    breaker = CircuitBreaker(
        failure_threshold=2,
        recovery_timeout_seconds=15.0,
        clock=clock,
        provider_name="groq",
    )
    server_err = _make_status_error(groq.InternalServerError, 502)
    client, completions = _make_client([server_err, server_err, _make_completion("unused")])
    adapter = GroqAdapter(
        api_key=SecretStr("secret-key"),
        max_retries=0,
        client=client,
        circuit_breaker=breaker,
    )

    with pytest.raises(LLMServerError):
        await adapter.complete(_base_request())
    assert breaker.state == CircuitState.CLOSED

    with pytest.raises(LLMServerError):
        await adapter.complete(_base_request())
    assert breaker.state == CircuitState.OPEN

    with pytest.raises(CircuitBreakerOpenError):
        await adapter.complete(_base_request())
    assert len(completions.calls) == 2

    now = 116.0
    assert breaker.state == CircuitState.HALF_OPEN
    recovered = await adapter.complete(_base_request())
    assert recovered.content == "unused"
    assert breaker.state == CircuitState.CLOSED


@pytest.mark.asyncio
async def test_groq_adapter_maps_bad_request_without_retry() -> None:
    err = _make_status_error(groq.BadRequestError, 400)
    client, completions = _make_client([err])
    adapter = GroqAdapter(api_key=SecretStr("secret-key"), max_retries=2, client=client)

    with pytest.raises(LLMInvalidRequestError):
        await adapter.complete(_base_request())
    assert len(completions.calls) == 1
