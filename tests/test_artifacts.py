import uuid

import pytest

from frontman.agents.contracts import ArtifactType
from frontman.core.errors import ArtifactError
from frontman.orchestrator.artifacts import ArtifactRecord, ArtifactService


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
