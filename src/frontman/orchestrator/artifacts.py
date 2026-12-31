import hashlib
import hmac
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import Enum
from typing import Protocol

from sqlalchemy.orm import Session

from frontman.core.errors import ArtifactError
from frontman.db.models import Artifact
from frontman.db.repositories import ArtifactRepository

ARTIFACT_LIFECYCLE_ORDER: tuple[str, ...] = (
    "requirements",
    "spec",
    "architecture",
    "task_plan",
    "implementation",
    "verification_evidence",
    "delivery_report",
)

_LIFECYCLE_INDEX: dict[str, int] = {
    stage: idx for idx, stage in enumerate(ARTIFACT_LIFECYCLE_ORDER)
}


class ArtifactLike(Protocol):
    id: uuid.UUID
    project_id: uuid.UUID
    type: str
    version: int
    content: str
    checksum: str
    is_approved: bool


@dataclass
class ArtifactRecord:
    """In-memory artifact representation mirroring the SQLAlchemy Artifact model."""

    id: uuid.UUID
    project_id: uuid.UUID
    type: str
    version: int
    content: str
    checksum: str
    is_approved: bool = False
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))


def normalize_artifact_type(artifact_type: Enum | str) -> str:
    """Normalize and validate an artifact type against ``ARTIFACT_LIFECYCLE_ORDER``."""
    raw = artifact_type.value if isinstance(artifact_type, Enum) else str(artifact_type)
    normalized = raw.strip().lower()
    if normalized not in _LIFECYCLE_INDEX:
        raise ArtifactError(
            f"Unsupported artifact type: {artifact_type!r}.",
            code="INVALID_ARTIFACT_TYPE",
            context={"artifact_type": str(artifact_type)},
        )
    return normalized


def required_predecessors(artifact_type: Enum | str) -> tuple[str, ...]:
    """Return all lifecycle artifact types that precede ``artifact_type``."""
    normalized = normalize_artifact_type(artifact_type)
    idx = _LIFECYCLE_INDEX[normalized]
    return ARTIFACT_LIFECYCLE_ORDER[:idx]


class ArtifactService:
    """Manages versioned, checksum-verified factory artifacts in DB or memory."""

    def __init__(
        self,
        repository: ArtifactRepository | None = None,
        *,
        strict_lifecycle: bool = False,
    ) -> None:
        self._repository = repository or ArtifactRepository()
        self._strict_lifecycle = strict_lifecycle
        self._memory_by_id: dict[uuid.UUID, ArtifactRecord] = {}
        self._memory_by_project: dict[uuid.UUID, list[ArtifactRecord]] = {}

    @staticmethod
    def compute_checksum(content: str) -> str:
        """Return canonical ``sha256:<hex>`` checksum for ``content``."""
        digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
        return f"sha256:{digest}"

    @staticmethod
    def verify_integrity(artifact: ArtifactLike) -> bool:
        """Verify that ``artifact.checksum`` matches ``artifact.content``."""
        if not artifact.checksum.startswith("sha256:"):
            return False
        expected = ArtifactService.compute_checksum(artifact.content)
        return hmac.compare_digest(artifact.checksum, expected)

    def validate_lifecycle_order(
        self,
        session: Session | None = None,
        *,
        project_id: uuid.UUID,
        artifact_type: Enum | str,
    ) -> None:
        """Ensure all prerequisite lifecycle stages exist before creating ``artifact_type``."""
        normalized_type = normalize_artifact_type(artifact_type)
        predecessors = required_predecessors(normalized_type)
        if not predecessors:
            return

        existing_types = {art.type for art in self.list_artifacts(session, project_id)}
        missing = [pred for pred in predecessors if pred not in existing_types]
        if missing:
            raise ArtifactError(
                f"Cannot create '{normalized_type}' artifact before prerequisite stage(s): "
                f"{', '.join(missing)}.",
                code="INVALID_ARTIFACT_LIFECYCLE_ORDER",
                context={
                    "project_id": str(project_id),
                    "artifact_type": normalized_type,
                    "missing_predecessors": missing,
                },
            )

    def create_artifact(
        self,
        session: Session | None = None,
        *,
        project_id: uuid.UUID,
        artifact_type: Enum | str,
        content: str,
        is_approved: bool = False,
        enforce_lifecycle: bool | None = None,
    ) -> Artifact | ArtifactRecord:
        normalized_type = normalize_artifact_type(artifact_type)
        should_enforce = self._strict_lifecycle if enforce_lifecycle is None else enforce_lifecycle
        if should_enforce:
            self.validate_lifecycle_order(
                session,
                project_id=project_id,
                artifact_type=normalized_type,
            )

        checksum = self.compute_checksum(content)
        if session is not None:
            next_version = self._repository.get_next_version(session, project_id, normalized_type)
            return self._repository.create(
                session,
                project_id=project_id,
                artifact_type=normalized_type,
                version=next_version,
                content=content,
                checksum=checksum,
                is_approved=is_approved,
            )

        existing = [
            rec
            for rec in self._memory_by_project.get(project_id, [])
            if rec.type == normalized_type
        ]
        next_version = max((rec.version for rec in existing), default=0) + 1
        record = ArtifactRecord(
            id=uuid.uuid4(),
            project_id=project_id,
            type=normalized_type,
            version=next_version,
            content=content,
            checksum=checksum,
            is_approved=is_approved,
        )
        self._memory_by_id[record.id] = record
        self._memory_by_project.setdefault(project_id, []).append(record)
        return record

    def approve_artifact(
        self,
        session: Session | None = None,
        artifact_id: uuid.UUID | None = None,
        *,
        approved: bool = True,
    ) -> Artifact | ArtifactRecord:
        if artifact_id is None:
            raise ArtifactError("artifact_id is required.", code="MISSING_ARTIFACT_ID")

        if session is not None:
            existing = self._repository.get(session, artifact_id)
            if existing is None:
                raise ArtifactError(
                    f"Artifact {artifact_id} not found.",
                    code="ARTIFACT_NOT_FOUND",
                    context={"artifact_id": str(artifact_id)},
                )
            return self._repository.mark_approved(session, artifact_id, approved=approved)

        record = self._memory_by_id.get(artifact_id)
        if record is None:
            raise ArtifactError(
                f"Artifact {artifact_id} not found.",
                code="ARTIFACT_NOT_FOUND",
                context={"artifact_id": str(artifact_id)},
            )
        record.is_approved = approved
        return record

    def get_artifact(
        self,
        session: Session | None = None,
        artifact_id: uuid.UUID | None = None,
    ) -> Artifact | ArtifactRecord | None:
        if artifact_id is None:
            raise ArtifactError("artifact_id is required.", code="MISSING_ARTIFACT_ID")
        if session is not None:
            return self._repository.get(session, artifact_id)
        return self._memory_by_id.get(artifact_id)

    def get_latest(
        self,
        session: Session | None = None,
        project_id: uuid.UUID | None = None,
        artifact_type: Enum | str | None = None,
    ) -> Artifact | ArtifactRecord | None:
        if project_id is None:
            raise ArtifactError("project_id is required.", code="MISSING_PROJECT_ID")
        if artifact_type is None:
            raise ArtifactError("artifact_type is required.", code="MISSING_ARTIFACT_TYPE")

        normalized_type = normalize_artifact_type(artifact_type)
        if session is not None:
            return self._repository.get_latest(session, project_id, normalized_type)

        matching = [
            rec
            for rec in self._memory_by_project.get(project_id, [])
            if rec.type == normalized_type
        ]
        if not matching:
            return None
        return max(matching, key=lambda rec: rec.version)

    def list_artifacts(
        self,
        session: Session | None = None,
        project_id: uuid.UUID | None = None,
        *,
        artifact_type: Enum | str | None = None,
    ) -> list[Artifact | ArtifactRecord]:
        if project_id is None:
            raise ArtifactError("project_id is required.", code="MISSING_PROJECT_ID")

        normalized_type = (
            normalize_artifact_type(artifact_type) if artifact_type is not None else None
        )
        if session is not None:
            return list(
                self._repository.list_for_project(
                    session,
                    project_id,
                    artifact_type=normalized_type,
                )
            )

        records: list[Artifact | ArtifactRecord] = [
            rec
            for rec in self._memory_by_project.get(project_id, [])
            if normalized_type is None or rec.type == normalized_type
        ]
        return sorted(records, key=lambda rec: (rec.type, rec.version))

    def get_lifecycle_status(
        self,
        session: Session | None = None,
        *,
        project_id: uuid.UUID,
    ) -> dict[str, int]:
        """Return the highest version recorded for each lifecycle stage present."""
        latest_versions: dict[str, int] = {}
        for art in self.list_artifacts(session, project_id):
            current = latest_versions.get(art.type, 0)
            if art.version > current:
                latest_versions[art.type] = art.version
        return latest_versions
