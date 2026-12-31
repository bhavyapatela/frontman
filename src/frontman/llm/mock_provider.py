import json
import types
import uuid
from collections import deque
from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime
from decimal import Decimal
from enum import Enum
from typing import Any, Literal, Union, get_args, get_origin

from pydantic import BaseModel, ValidationError
from pydantic.fields import FieldInfo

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
            payload = _synthesize_schema_payload(request.response_schema, request)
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


def _extract_user_hint(request: LLMRequest) -> str:
    for message in reversed(request.messages):
        if message.role.value == "user":
            first_line = message.content.strip().splitlines()[0] if message.content.strip() else ""
            return first_line[:80]
    return "frontman mission"


def _synthesize_known_payload(
    schema: type[BaseModel],
    request: LLMRequest,
) -> dict[str, Any] | None:
    fields = set(schema.model_fields.keys())
    name = schema.__name__
    hint = _extract_user_hint(request)

    if name == "_PlannerPayload" or {
        "functional_requirements",
        "non_functional_requirements",
        "missing_information",
        "assumptions",
        "risks",
    }.issubset(fields):
        return {
            "functional_requirements": [
                f"Deliver core functionality for {hint}",
                "Expose validated service interfaces and deterministic outputs",
            ],
            "non_functional_requirements": [
                "Enforce strict type safety and schema validation",
                "Maintain deterministic offline-capable verification",
            ],
            "missing_information": [],
            "assumptions": ["Standard Python 3.11+ project structure"],
            "risks": ["Requirement changes during downstream review"],
        }

    if name == "_ArchitectPayload" or {
        "components",
        "interfaces",
        "data_flows",
        "technology_tradeoffs",
        "architectural_risks",
    }.issubset(fields):
        return {
            "components": ["API Layer", "Domain Service", "Persistence Store"],
            "interfaces": ["ServiceProtocol", "RepositoryProtocol"],
            "data_flows": ["Client Request -> Validator -> Domain Service -> Store"],
            "technology_tradeoffs": ["Prefer Pydantic v2 schemas for boundary validation"],
            "architectural_risks": ["Schema drift across parallel components"],
        }

    if name == "_TaskPlanPayload" or (name.endswith("TaskPlanPayload") and "tasks" in fields):
        return {
            "tasks": [
                {
                    "key": "task-1",
                    "title": "Implement core domain module",
                    "description": "Build primary data models and core business logic.",
                    "acceptance_criteria": "Core unit tests and static checks pass.",
                    "depends_on": [],
                },
                {
                    "key": "task-2",
                    "title": "Add service integration and tests",
                    "description": "Wire service entrypoints and add end-to-end tests.",
                    "acceptance_criteria": "Integration verification passes cleanly.",
                    "depends_on": ["task-1"],
                },
            ]
        }

    if name == "_ImplementerPayload" or {
        "changed_files",
        "summary",
        "blockers",
    }.issubset(fields):
        payload: dict[str, Any] = {
            "changed_files": ["src/app.py"],
            "summary": "Implemented deterministic task changes.",
            "blockers": [],
        }
        if "file_edits" in fields:
            payload["file_edits"] = []
        return payload

    if name == "_DeliveryPayload":
        delivery_data: dict[str, Any] = {}
        for field_name, field_info in schema.model_fields.items():
            if field_name == "summary":
                delivery_data[field_name] = f"Completed deterministic delivery for {hint}."
            elif field_name in {"highlights", "recommendations", "next_steps"}:
                delivery_data[field_name] = [f"Deterministic {field_name} item"]
            elif field_name == "release_notes":
                delivery_data[field_name] = "All planned tasks verified and integrated."
            else:
                delivery_data[field_name] = _synthesize_field(field_name, field_info)
        return delivery_data

    return None


def _synthesize_schema_payload(
    schema: type[BaseModel],
    request: LLMRequest,
) -> dict[str, Any]:
    known = _synthesize_known_payload(schema, request)
    if known is not None:
        for field_name, field_info in schema.model_fields.items():
            if field_name not in known:
                known[field_name] = _synthesize_field(field_name, field_info)
        return known

    return {
        field_name: _synthesize_field(field_name, field_info)
        for field_name, field_info in schema.model_fields.items()
    }


def _synthesize_field(field_name: str, field_info: FieldInfo) -> Any:
    annotation = field_info.annotation
    min_length: int | None = None
    gt_val: float | None = None
    ge_val: float | None = None

    for meta in field_info.metadata:
        meta_min = getattr(meta, "min_length", None)
        if isinstance(meta_min, int):
            min_length = meta_min if min_length is None else max(min_length, meta_min)
        meta_gt = getattr(meta, "gt", None)
        if isinstance(meta_gt, (int, float)):
            gt_val = float(meta_gt)
        meta_ge = getattr(meta, "ge", None)
        if isinstance(meta_ge, (int, float)):
            ge_val = float(meta_ge)

    return _synthesize_type(
        annotation,
        field_name=field_name,
        min_length=min_length,
        gt_val=gt_val,
        ge_val=ge_val,
    )


def _synthesize_type(
    annotation: Any,
    *,
    field_name: str,
    min_length: int | None = None,
    gt_val: float | None = None,
    ge_val: float | None = None,
) -> Any:
    if annotation is None or annotation is type(None):
        return None

    origin = get_origin(annotation)
    args = get_args(annotation)

    if origin is Union or origin is types.UnionType:
        non_none = [arg for arg in args if arg is not type(None)]
        if not non_none:
            return None
        return _synthesize_type(
            non_none[0],
            field_name=field_name,
            min_length=min_length,
            gt_val=gt_val,
            ge_val=ge_val,
        )

    if origin is Literal:
        return args[0]

    if isinstance(annotation, type) and issubclass(annotation, Enum):
        members = list(annotation)
        return members[0].value if members else ""

    if annotation is bool:
        return False

    if annotation is int:
        candidate = 1
        if ge_val is not None:
            candidate = max(candidate, int(ge_val))
        if gt_val is not None:
            candidate = max(candidate, int(gt_val) + 1)
        return candidate

    if annotation is float:
        candidate_f = 1.0
        if ge_val is not None:
            candidate_f = max(candidate_f, ge_val)
        if gt_val is not None:
            candidate_f = max(candidate_f, gt_val + 0.5)
        return candidate_f

    if annotation is Decimal:
        candidate_d = Decimal("1.00")
        if ge_val is not None and Decimal(str(ge_val)) > candidate_d:
            candidate_d = Decimal(str(ge_val))
        if gt_val is not None and Decimal(str(gt_val)) >= candidate_d:
            candidate_d = Decimal(str(gt_val)) + Decimal("1.00")
        return candidate_d

    if annotation is str:
        base = f"mock_{field_name}"
        if min_length is not None and len(base) < min_length:
            base = base.ljust(min_length, "_")
        return base

    if annotation is uuid.UUID:
        return uuid.UUID("00000000-0000-4000-8000-000000000001")

    if annotation is datetime:
        return datetime(2026, 1, 1, tzinfo=UTC)

    if annotation is date:
        return date(2026, 1, 1)

    if origin in {list, Sequence}:
        elem_type = args[0] if args else str
        count = max(1, min_length or 0)
        return [
            _synthesize_type(elem_type, field_name=f"{field_name}_{idx}") for idx in range(count)
        ]

    if origin is set:
        elem_type = args[0] if args else str
        return {_synthesize_type(elem_type, field_name=field_name)}

    if origin is tuple:
        if len(args) == 2 and args[1] is Ellipsis:
            return [_synthesize_type(args[0], field_name=field_name)]
        return tuple(
            _synthesize_type(arg, field_name=f"{field_name}_{i}") for i, arg in enumerate(args)
        )

    if origin in {dict, Mapping}:
        key_type = args[0] if len(args) >= 1 else str
        val_type = args[1] if len(args) >= 2 else str
        k = _synthesize_type(key_type, field_name=f"{field_name}_key")
        v = _synthesize_type(val_type, field_name=f"{field_name}_val")
        return {k: v}

    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        return {
            sub_name: _synthesize_field(sub_name, sub_info)
            for sub_name, sub_info in annotation.model_fields.items()
        }

    return f"mock_{field_name}"
