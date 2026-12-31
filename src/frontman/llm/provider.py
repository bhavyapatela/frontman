from typing import Protocol, runtime_checkable

from frontman.llm.contracts import LLMRequest, LLMResponse


@runtime_checkable
class LLMProvider(Protocol):
    async def complete(self, request: LLMRequest) -> LLMResponse: ...
