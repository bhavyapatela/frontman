import os
from pathlib import Path

import pytest

from frontman.workspace import (
    WorkspaceBoundaryError,
    WorkspaceError,
    WorkspaceManager,
    WorkspaceNotFoundError,
)


def test_create_and_register_workspace(tmp_path: Path) -> None:
    mgr = WorkspaceManager()
    ws = tmp_path / "proj"
    created = mgr.create_workspace(ws)
    assert created == ws.resolve()
    assert mgr.exists(ws)

    registered = mgr.register_workspace(ws)
    assert registered == created

    meta = mgr.get_metadata(ws)
    assert meta.exists is True
    assert meta.is_git_repo is False


def test_missing_workspace_raises(tmp_path: Path) -> None:
    mgr = WorkspaceManager()
    with pytest.raises(WorkspaceNotFoundError):
        mgr.register_workspace(tmp_path / "missing")


def test_valid_file_operations_and_listing(tmp_path: Path) -> None:
    mgr = WorkspaceManager()
    ws = mgr.create_workspace(tmp_path / "ws")
    mgr.write_file(ws, "src/app.py", "print('ok')\n")
    assert mgr.read_file(ws, "src/app.py") == "print('ok')\n"

    entries = mgr.list_dir(ws, "src")
    assert entries == [Path("src/app.py")]


def test_path_traversal_and_absolute_paths_blocked(tmp_path: Path) -> None:
    mgr = WorkspaceManager()
    ws = mgr.create_workspace(tmp_path / "ws")

    with pytest.raises(WorkspaceBoundaryError):
        mgr.resolve_path(ws, "../outside.txt")

    with pytest.raises(WorkspaceBoundaryError):
        mgr.resolve_path(ws, (tmp_path / "abs.txt").resolve())

    with pytest.raises(WorkspaceBoundaryError):
        mgr.read_file(ws, ".env")


def test_symlink_escape_blocked(tmp_path: Path) -> None:
    mgr = WorkspaceManager()
    ws = mgr.create_workspace(tmp_path / "ws")
    outside = tmp_path / "outside.txt"
    outside.write_text("secret", encoding="utf-8")

    link = ws / "escape.txt"
    try:
        os.symlink(outside, link)
    except OSError:
        pytest.skip("Symlink creation requires elevated privileges on this Windows host")

    with pytest.raises(WorkspaceBoundaryError):
        mgr.read_file(ws, "escape.txt")


def test_remove_workspace_requires_explicit_confirm(tmp_path: Path) -> None:
    mgr = WorkspaceManager()
    ws = mgr.create_workspace(tmp_path / "ws")
    mgr.write_file(ws, "a.txt", "data")

    with pytest.raises(WorkspaceError, match="confirm=True"):
        mgr.remove_workspace(ws)
    assert mgr.exists(ws)

    mgr.remove_workspace(ws, confirm=True)
    assert not mgr.exists(ws)
