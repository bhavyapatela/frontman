import uuid
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field


class MessageRole(StrEnum):
    SYSTEM = "system"
    USER = "user"
    ASSISTANT = "assistant"


class LLMMessage(BaseModel):
    role: MessageRole
    content: str


class LLMRequest(BaseModel):
    messages: list[LLMMessage] = Field(min_length=1)
    model: str | None = None
    temperature: float = Field(default=0.2, ge=0.0, le=2.0)
    max_tokens: int = Field(default=2048, gt=0)
    response_schema: type[BaseModel] | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)

    @property
    def agent_role(self) -> str:
        raw = self.metadata.get("agent_role")
        if raw is None:
            return "unknown"
        value = str(raw).strip()
        return value or "unknown"

    @property
    def task_id(self) -> uuid.UUID | None:
        raw = self.metadata.get("task_id")
        if isinstance(raw, uuid.UUID):
            return raw
        if isinstance(raw, str):
            try:
                return uuid.UUID(raw)
            except ValueError:
                return None
        return None

    def with_metadata(self, **extra: Any) -> "LLMRequest":
        merged = {**self.metadata, **extra}
        return self.model_copy(update={"metadata": merged})


class LLMResponse(BaseModel):
    content: str
    parsed: BaseModel | None = None
    provider: str
    model: str
    finish_reason: str | None = None
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    total_tokens: int | None = None
    usage_estimated: bool = False
    metadata: dict[str, Any] = Field(default_factory=dict)
