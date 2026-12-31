import hashlib
import hmac
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import Enum
from typing import Protocol

from frontman.core.errors import ArtifactError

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


class ArtifactService:
    """Manages versioned, checksum-verified factory artifacts."""

    def __init__(self, *, strict_lifecycle: bool = False) -> None:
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

    def create_artifact(
        self,
        *,
        project_id: uuid.UUID,
        artifact_type: Enum | str,
        content: str,
        is_approved: bool = False,
    ) -> ArtifactRecord:
        normalized_type = normalize_artifact_type(artifact_type)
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
            checksum=self.compute_checksum(content),
            is_approved=is_approved,
        )
        self._memory_by_id[record.id] = record
        self._memory_by_project.setdefault(project_id, []).append(record)
        return record

    def approve_artifact(
        self,
        artifact_id: uuid.UUID,
        *,
        approved: bool = True,
    ) -> ArtifactRecord:
        record = self._memory_by_id.get(artifact_id)
        if record is None:
            raise ArtifactError(
                f"Artifact {artifact_id} not found.",
                code="ARTIFACT_NOT_FOUND",
                context={"artifact_id": str(artifact_id)},
            )
        record.is_approved = approved
        return record

    def get_artifact(self, artifact_id: uuid.UUID) -> ArtifactRecord | None:
        return self._memory_by_id.get(artifact_id)

    def get_latest(
        self,
        project_id: uuid.UUID,
        artifact_type: Enum | str,
    ) -> ArtifactRecord | None:
        normalized_type = normalize_artifact_type(artifact_type)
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
        project_id: uuid.UUID,
        *,
        artifact_type: Enum | str | None = None,
    ) -> list[ArtifactRecord]:
        normalized_type = (
            normalize_artifact_type(artifact_type) if artifact_type is not None else None
        )
        records = [
            rec
            for rec in self._memory_by_project.get(project_id, [])
            if normalized_type is None or rec.type == normalized_type
        ]
        return sorted(records, key=lambda rec: (rec.type, rec.version))
