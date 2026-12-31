import json
import re
from typing import TypeVar

from pydantic import BaseModel, ValidationError

from frontman.llm.contracts import LLMMessage, LLMRequest, LLMResponse, MessageRole
from frontman.llm.errors import LLMInvalidResponseError
from frontman.llm.provider import LLMProvider

_TModel = TypeVar("_TModel", bound=BaseModel)
_CODE_FENCE_RE = re.compile(r"```(?:json|JSON)?\s*\n?(.*?)```", re.DOTALL)


def _find_balanced_slice(text: str, start_idx: int) -> str | None:
    open_ch = text[start_idx]
    close_ch = "}" if open_ch == "{" else "]"
    depth = 0
    in_string = False
    escaped = False

    for idx in range(start_idx, len(text)):
        ch = text[idx]
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
            continue

        if ch == '"':
            in_string = True
        elif ch == open_ch:
            depth += 1
        elif ch == close_ch:
            depth -= 1
            if depth == 0:
                return text[start_idx : idx + 1]
    return None


def _extract_balanced_json(text: str) -> str | None:
    first_balanced: str | None = None
    for idx, ch in enumerate(text):
        if ch not in "{[":
            continue
        candidate = _find_balanced_slice(text, idx)
        if candidate is None:
            continue
        if first_balanced is None:
            first_balanced = candidate
        try:
            json.loads(candidate)
            return candidate
        except json.JSONDecodeError:
            continue
    return first_balanced


def extract_json_payload(raw_text: str) -> str:
    stripped = raw_text.strip()
    if not stripped:
        return ""

    if stripped[0] in "{[":
        try:
            json.loads(stripped)
            return stripped
        except json.JSONDecodeError:
            pass

    for match in _CODE_FENCE_RE.finditer(stripped):
        fenced = match.group(1).strip()
        if not fenced:
            continue
        extracted = _extract_balanced_json(fenced)
        if extracted is not None:
            return extracted
        return fenced

    extracted = _extract_balanced_json(stripped)
    if extracted is not None:
        return extracted
    return stripped


def validate_structured_output(
    raw_text: str,
    schema: type[_TModel],
    *,
    provider: str = "unknown",
) -> _TModel:
    payload = extract_json_payload(raw_text)
    try:
        return schema.model_validate_json(payload)
    except ValidationError as exc:
        raise LLMInvalidResponseError(
            f"Response failed structured schema validation for {schema.__name__}: {exc}",
            provider=provider,
            raw_content=raw_text,
        ) from exc


async def complete_with_repair(
    provider: LLMProvider,
    request: LLMRequest,
    *,
    max_repairs: int = 1,
) -> LLMResponse:
    if max_repairs < 0:
        raise ValueError("max_repairs must be >= 0.")

    if request.response_schema is None:
        return await provider.complete(request)

    schema = request.response_schema
    current_request = request
    last_error: LLMInvalidResponseError | None = None

    for attempt in range(max_repairs + 1):
        raw_content: str | None = None
        try:
            response = await provider.complete(current_request)
        except LLMInvalidResponseError as exc:
            last_error = exc
            raw_content = exc.raw_content
            error_feedback = str(exc)
        else:
            if response.parsed is not None and isinstance(response.parsed, schema):
                return response
            try:
                parsed = validate_structured_output(
                    response.content,
                    schema,
                    provider=response.provider,
                )
                return response.model_copy(update={"parsed": parsed})
            except LLMInvalidResponseError as exc:
                last_error = exc
                raw_content = response.content
                error_feedback = str(exc)

        if attempt >= max_repairs:
            break

        repair_messages = list(request.messages)
        if raw_content is not None:
            repair_messages.append(
                LLMMessage(role=MessageRole.ASSISTANT, content=raw_content),
            )
        repair_messages.append(
            LLMMessage(
                role=MessageRole.USER,
                content=(
                    f"Your previous response failed JSON schema validation for {schema.__name__}: "
                    f"{error_feedback}. Return ONLY valid JSON matching the required schema."
                ),
            ),
        )
        current_request = request.model_copy(update={"messages": repair_messages})

    assert last_error is not None
    raise last_error
