from typing import Protocol

from frontman.llm.contracts import LLMRequest, LLMResponse


class LLMProvider(Protocol):
    async def complete(self, request: LLMRequest) -> LLMResponse: ...
