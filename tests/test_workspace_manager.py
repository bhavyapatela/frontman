import os
import subprocess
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


def test_nested_symlink_escape_for_nonexistent_target_blocked(tmp_path: Path) -> None:
    mgr = WorkspaceManager()
    ws = mgr.create_workspace(tmp_path / "ws")
    outside_dir = tmp_path / "outside_dir"
    outside_dir.mkdir()

    escape_dir = ws / "linked_dir"
    try:
        os.symlink(outside_dir, escape_dir, target_is_directory=True)
    except OSError:
        pytest.skip("Symlink creation requires elevated privileges on this Windows host")

    with pytest.raises(WorkspaceBoundaryError):
        mgr.resolve_path(ws, "linked_dir/nested_new/secret.txt")

    with pytest.raises(WorkspaceBoundaryError):
        mgr.write_file(ws, "linked_dir/nested_new/secret.txt", "blocked")


def test_nested_secret_patterns_blocked(tmp_path: Path) -> None:
    mgr = WorkspaceManager()
    ws = mgr.create_workspace(tmp_path / "ws")
    (ws / "sub").mkdir()
    (ws / "sub" / ".env.local").write_text("SECRET=1", encoding="utf-8")
    (ws / "certs").mkdir()
    (ws / "certs" / "server.pem").write_text("pem", encoding="utf-8")
    (ws / "keys").mkdir()
    (ws / "keys" / "app.key").write_text("key", encoding="utf-8")
    (ws / "ssh").mkdir()
    (ws / "ssh" / "id_rsa").write_text("rsa", encoding="utf-8")
    (ws / "ssh" / "id_ed25519").write_text("ed", encoding="utf-8")
    (ws / "cfg").mkdir()
    (ws / "cfg" / "secrets.json").write_text("{}", encoding="utf-8")
    (ws / "nested" / ".git").mkdir(parents=True)
    (ws / "nested" / ".git" / "config").write_text("", encoding="utf-8")

    blocked_paths = [
        ".env",
        ".env.production",
        "sub/.env.local",
        "certs/server.pem",
        "keys/app.key",
        "ssh/id_rsa",
        "ssh/id_ed25519",
        "cfg/secrets.json",
        "nested/.git/config",
    ]
    for rel in blocked_paths:
        with pytest.raises(WorkspaceBoundaryError):
            mgr.resolve_path(ws, rel)

    assert mgr.list_dir(ws, "sub") == []
    assert mgr.list_dir(ws, "certs") == []
    assert mgr.list_dir(ws, "cfg") == []


def test_binary_file_and_max_size_rejected(tmp_path: Path) -> None:
    mgr = WorkspaceManager(max_file_bytes=64)
    ws = mgr.create_workspace(tmp_path / "ws")

    binary_path = ws / "bin.dat"
    binary_path.write_bytes(b"abc\x00def")
    with pytest.raises(WorkspaceError, match="Binary or null-byte"):
        mgr.read_file(ws, "bin.dat")

    invalid_utf8 = ws / "bad_utf8.txt"
    invalid_utf8.write_bytes(b"\xff\xfe\xfd")
    with pytest.raises(WorkspaceError, match="UTF-8"):
        mgr.read_file(ws, "bad_utf8.txt")

    large_path = ws / "large.txt"
    large_path.write_text("x" * 100, encoding="utf-8")
    with pytest.raises(WorkspaceError, match="maximum allowed size"):
        mgr.read_file(ws, "large.txt")

    with pytest.raises(WorkspaceError, match="maximum allowed size"):
        mgr.write_file(ws, "too_big.txt", "y" * 100)


def test_file_exists_and_diff_summary(tmp_path: Path) -> None:
    mgr = WorkspaceManager()
    ws = mgr.create_workspace(tmp_path / "ws")
    assert mgr.file_exists(ws, "missing.txt") is False
    mgr.write_file(ws, "hello.txt", "world\n")
    assert mgr.file_exists(ws, "hello.txt") is True

    with pytest.raises(WorkspaceBoundaryError):
        mgr.file_exists(ws, "../escape.txt")

    assert mgr.get_diff_summary(ws) == ""

    subprocess.run(["git", "init", "-b", "main"], cwd=ws, check=True, capture_output=True)
    summary = mgr.get_diff_summary(ws)
    assert "hello.txt" in summary


def test_unc_paths_rejected_with_boundary_error(tmp_path: Path) -> None:
    mgr = WorkspaceManager()
    ws = mgr.create_workspace(tmp_path / "ws")

    for unc in (
        r"\\server\share\file.txt",
        "//server/share/file.txt",
        r"\\127.0.0.1\c$\secret.txt",
    ):
        with pytest.raises(WorkspaceBoundaryError, match="UNC"):
            mgr.resolve_path(ws, unc)
        with pytest.raises(WorkspaceBoundaryError, match="UNC"):
            mgr.read_file(ws, unc)
        with pytest.raises(WorkspaceBoundaryError, match="UNC"):
            mgr.write_file(ws, unc, "blocked")
