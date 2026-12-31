import uuid
from unittest.mock import MagicMock

import pytest
from sqlalchemy.orm import Session

from frontman.agents.contracts import ArtifactType
from frontman.core.errors import ArtifactError
from frontman.db.models import Artifact
from frontman.db.repositories import ArtifactRepository
from frontman.orchestrator.artifacts import (
    ARTIFACT_LIFECYCLE_ORDER,
    ArtifactRecord,
    ArtifactService,
    required_predecessors,
)


def test_checksum_format_and_tamper_detection() -> None:
    service = ArtifactService()
    project_id = uuid.uuid4()

    artifact = service.create_artifact(
        project_id=project_id,
        artifact_type=ArtifactType.REQUIREMENTS,
        content='{"requirements": ["auth", "api"]}',
    )
    assert isinstance(artifact, ArtifactRecord)
    assert artifact.checksum.startswith("sha256:")
    assert len(artifact.checksum) == len("sha256:") + 64
    assert service.verify_integrity(artifact) is True

    artifact.content = '{"requirements": ["tampered"]}'
    assert service.verify_integrity(artifact) is False

    artifact.content = '{"requirements": ["auth", "api"]}'
    assert service.verify_integrity(artifact) is True
    artifact.checksum = "md5:deadbeef"
    assert service.verify_integrity(artifact) is False


def test_monotonic_versioning_per_project_and_type() -> None:
    service = ArtifactService()
    p1 = uuid.uuid4()
    p2 = uuid.uuid4()

    r1 = service.create_artifact(project_id=p1, artifact_type="requirements", content="req v1")
    r2 = service.create_artifact(project_id=p1, artifact_type="requirements", content="req v2")
    s1 = service.create_artifact(project_id=p1, artifact_type="spec", content="spec v1")
    p2_r1 = service.create_artifact(
        project_id=p2, artifact_type="requirements", content="p2 req v1"
    )

    assert r1.version == 1
    assert r2.version == 2
    assert s1.version == 1
    assert p2_r1.version == 1

    latest_p1_req = service.get_latest(None, p1, ArtifactType.REQUIREMENTS)
    assert latest_p1_req is not None and latest_p1_req.id == r2.id
    assert len(service.list_artifacts(None, p1)) == 3
    assert [a.version for a in service.list_artifacts(None, p1, artifact_type="requirements")] == [
        1,
        2,
    ]


def test_artifact_approval_and_unknown_type_errors() -> None:
    service = ArtifactService()
    project_id = uuid.uuid4()

    art = service.create_artifact(project_id=project_id, artifact_type="spec", content="spec body")
    assert art.is_approved is False

    approved = service.approve_artifact(None, art.id)
    assert approved.is_approved is True

    fetched = service.get_artifact(None, art.id)
    assert fetched is not None and fetched.is_approved is True

    with pytest.raises(ArtifactError) as exc_unknown:
        service.create_artifact(project_id=project_id, artifact_type="unknown_kind", content="x")
    assert exc_unknown.value.code == "INVALID_ARTIFACT_TYPE"

    with pytest.raises(ArtifactError) as exc_missing:
        service.approve_artifact(None, uuid.uuid4())
    assert exc_missing.value.code == "ARTIFACT_NOT_FOUND"


def test_lifecycle_order_validation_and_progression() -> None:
    assert ARTIFACT_LIFECYCLE_ORDER == (
        "requirements",
        "spec",
        "architecture",
        "task_plan",
        "implementation",
        "verification_evidence",
        "delivery_report",
    )
    assert required_predecessors("architecture") == ("requirements", "spec")

    service = ArtifactService(strict_lifecycle=True)
    project_id = uuid.uuid4()

    with pytest.raises(ArtifactError) as exc_order:
        service.create_artifact(
            None,
            project_id=project_id,
            artifact_type="architecture",
            content="premature arch",
        )
    assert exc_order.value.code == "INVALID_ARTIFACT_LIFECYCLE_ORDER"

    for stage in ARTIFACT_LIFECYCLE_ORDER:
        created = service.create_artifact(
            None,
            project_id=project_id,
            artifact_type=stage,
            content=f"{stage} v1",
        )
        assert created.version == 1

    # Feedback revision on an earlier stage succeeds once prerequisites exist
    req_v2 = service.create_artifact(
        None,
        project_id=project_id,
        artifact_type="requirements",
        content="requirements v2",
    )
    assert req_v2.version == 2
    status = service.get_lifecycle_status(None, project_id=project_id)
    assert status["requirements"] == 2
    assert status["delivery_report"] == 1


def test_artifact_service_sqlalchemy_repository_persistence() -> None:
    mock_session = MagicMock(spec=Session)
    mock_repo = MagicMock(spec=ArtifactRepository)
    project_id = uuid.uuid4()
    artifact_id = uuid.uuid4()

    expected_checksum = ArtifactService.compute_checksum("persisted spec")
    stored_row = Artifact(
        id=artifact_id,
        project_id=project_id,
        type="spec",
        version=3,
        content="persisted spec",
        checksum=expected_checksum,
        is_approved=False,
    )
    mock_repo.get_next_version.return_value = 3
    mock_repo.create.return_value = stored_row
    mock_repo.get.return_value = stored_row
    mock_repo.get_latest.return_value = stored_row
    mock_repo.list_for_project.return_value = [stored_row]

    def _approve(_session: Session, _aid: uuid.UUID, *, approved: bool = True) -> Artifact:
        stored_row.is_approved = approved
        return stored_row

    mock_repo.mark_approved.side_effect = _approve

    service = ArtifactService(repository=mock_repo)
    created = service.create_artifact(
        mock_session,
        project_id=project_id,
        artifact_type=ArtifactType.SPEC,
        content="persisted spec",
    )
    assert created is stored_row
    assert service.verify_integrity(created) is True
    mock_repo.get_next_version.assert_called_once_with(mock_session, project_id, "spec")
    mock_repo.create.assert_called_once_with(
        mock_session,
        project_id=project_id,
        artifact_type="spec",
        version=3,
        content="persisted spec",
        checksum=expected_checksum,
        is_approved=False,
    )

    approved = service.approve_artifact(mock_session, artifact_id)
    assert approved.is_approved is True
    assert service.get_latest(mock_session, project_id, "spec") is stored_row
    assert service.list_artifacts(mock_session, project_id, artifact_type="spec") == [stored_row]
