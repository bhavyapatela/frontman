import fnmatch
import shutil
import subprocess
from pathlib import Path

from pydantic import BaseModel

DEFAULT_PROTECTED_PATHS = frozenset({".git", ".env"})
DEFAULT_MAX_FILE_BYTES = 5 * 1024 * 1024
DEFAULT_SECRET_PATTERNS: tuple[str, ...] = (
    ".git",
    ".env",
    ".env.*",
    "*.pem",
    "*.key",
    "id_rsa",
    "id_ed25519",
    "secrets.*",
)


class WorkspaceError(Exception):
    pass


class WorkspaceBoundaryError(WorkspaceError):
    pass


class WorkspaceNotFoundError(WorkspaceError):
    pass


class WorkspaceMetadata(BaseModel):
    root_path: Path
    exists: bool
    is_git_repo: bool
    file_count: int


class WorkspaceManager:
    def __init__(
        self,
        protected_paths: frozenset[str] | None = None,
        secret_patterns: tuple[str, ...] | None = None,
        max_file_bytes: int = DEFAULT_MAX_FILE_BYTES,
    ) -> None:
        if max_file_bytes <= 0:
            raise WorkspaceError("max_file_bytes must be a positive integer.")
        self._protected_paths = (
            protected_paths if protected_paths is not None else DEFAULT_PROTECTED_PATHS
        )
        self._protected_paths_lower = frozenset(p.lower() for p in self._protected_paths)
        self._secret_patterns = (
            secret_patterns if secret_patterns is not None else DEFAULT_SECRET_PATTERNS
        )
        self._max_file_bytes = max_file_bytes

    @property
    def max_file_bytes(self) -> int:
        return self._max_file_bytes

    def _is_protected_segment(self, segment: str) -> bool:
        lowered = segment.lower()
        if segment in self._protected_paths or lowered in self._protected_paths_lower:
            return True
        return any(fnmatch.fnmatch(lowered, pattern) for pattern in self._secret_patterns)

    def create_workspace(self, path: Path) -> Path:
        if path.exists() and not path.is_dir():
            raise WorkspaceError(f"Workspace path exists and is not a directory: {path}")
        path.mkdir(parents=True, exist_ok=True)
        return path.resolve(strict=True)

    def register_workspace(self, path: Path) -> Path:
        return self.validate_workspace(path)

    def exists(self, workspace_root: Path) -> bool:
        return workspace_root.exists() and workspace_root.is_dir()

    def validate_workspace(self, workspace_root: Path) -> Path:
        if not self.exists(workspace_root):
            raise WorkspaceNotFoundError(f"Workspace does not exist: {workspace_root}")
        return workspace_root.resolve(strict=True)

    def resolve_path(self, workspace_root: Path, relative_path: str | Path) -> Path:
        root = self.validate_workspace(workspace_root)
        raw_path = str(relative_path)
        if "\x00" in raw_path:
            raise WorkspaceBoundaryError("Null byte in path is not permitted.")
        if raw_path.startswith(("\\\\", "//")):
            raise WorkspaceBoundaryError("UNC paths are not permitted.")

        candidate = Path(relative_path)
        if candidate.is_absolute() or candidate.drive or candidate.anchor:
            raise WorkspaceBoundaryError("Absolute paths are not permitted.")

        current = root
        for part in candidate.parts:
            if part in ("", "."):
                continue
            if part == "..":
                current = current.parent
                try:
                    current.relative_to(root)
                except ValueError as exc:
                    raise WorkspaceBoundaryError("Path escapes workspace boundary.") from exc
                continue

            next_path = current / part
            if next_path.is_symlink():
                try:
                    resolved_link = next_path.resolve(strict=True)
                    resolved_link.relative_to(root)
                except (OSError, ValueError) as exc:
                    raise WorkspaceBoundaryError("Symlink escapes workspace boundary.") from exc
                current = resolved_link
            elif next_path.exists():
                try:
                    resolved_existing = next_path.resolve(strict=True)
                    resolved_existing.relative_to(root)
                except (OSError, ValueError) as exc:
                    raise WorkspaceBoundaryError("Path escapes workspace boundary.") from exc
                current = resolved_existing
            else:
                current = next_path

        resolved = (root / candidate).resolve(strict=False)
        try:
            rel = resolved.relative_to(root)
        except ValueError as exc:
            raise WorkspaceBoundaryError("Path escapes workspace boundary.") from exc

        for part in candidate.parts:
            if part not in ("", ".", "..") and self._is_protected_segment(part):
                raise WorkspaceBoundaryError(f"Access to protected path '{part}' is blocked.")

        for part in rel.parts:
            if self._is_protected_segment(part):
                raise WorkspaceBoundaryError(f"Access to protected path '{part}' is blocked.")

        return resolved

    def read_file(self, workspace_root: Path, relative_path: str | Path) -> str:
        target = self.resolve_path(workspace_root, relative_path)
        if not target.is_file():
            raise WorkspaceNotFoundError(f"File not found: {relative_path}")
        size = target.stat().st_size
        if size > self._max_file_bytes:
            raise WorkspaceError(
                f"File exceeds maximum allowed size ({self._max_file_bytes} bytes): {relative_path}"
            )
        raw = target.read_bytes()
        if len(raw) > self._max_file_bytes:
            raise WorkspaceError(
                f"File exceeds maximum allowed size ({self._max_file_bytes} bytes): {relative_path}"
            )
        if b"\x00" in raw:
            raise WorkspaceError(f"Binary or null-byte file is not permitted: {relative_path}")
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise WorkspaceError(f"File is not valid UTF-8 text: {relative_path}") from exc

    def write_file(
        self,
        workspace_root: Path,
        relative_path: str | Path,
        content: str,
        *,
        overwrite: bool = True,
    ) -> Path:
        encoded = content.encode("utf-8")
        if len(encoded) > self._max_file_bytes:
            raise WorkspaceError(
                f"Content exceeds maximum allowed size ({self._max_file_bytes} bytes): "
                f"{relative_path}"
            )
        target = self.resolve_path(workspace_root, relative_path)
        if target.exists() and not overwrite:
            raise WorkspaceError(f"File already exists and overwrite=False: {relative_path}")
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("w", encoding="utf-8", newline="") as file:
            file.write(content)
        return target

    def list_dir(self, workspace_root: Path, relative_path: str | Path = ".") -> list[Path]:
        target = self.resolve_path(workspace_root, relative_path)
        if not target.is_dir():
            raise WorkspaceNotFoundError(f"Directory not found: {relative_path}")
        root = self.validate_workspace(workspace_root)
        return sorted(
            p.relative_to(root) for p in target.iterdir() if not self._is_protected_segment(p.name)
        )

    def file_exists(self, workspace_root: Path, relative_path: str | Path) -> bool:
        target = self.resolve_path(workspace_root, relative_path)
        return target.is_file()

    def get_diff_summary(self, workspace_root: Path, *, max_chars: int = 20000) -> str:
        root = self.validate_workspace(workspace_root)
        if not (root / ".git").exists():
            return ""
        status_proc = subprocess.run(
            ["git", "status", "--short"],
            cwd=str(root),
            capture_output=True,
            text=True,
            shell=False,
            check=False,
        )
        diff_proc = subprocess.run(
            ["git", "diff", "--stat"],
            cwd=str(root),
            capture_output=True,
            text=True,
            shell=False,
            check=False,
        )
        sections: list[str] = []
        status_out = status_proc.stdout.strip()
        if status_out:
            sections.append(f"status:\n{status_out}")
        diff_out = diff_proc.stdout.strip()
        if diff_out:
            sections.append(f"diff:\n{diff_out}")
        combined = "\n\n".join(sections)
        if len(combined) > max_chars:
            return combined[:max_chars] + "\n...[truncated]"
        return combined

    def get_metadata(self, workspace_root: Path) -> WorkspaceMetadata:
        root = self.validate_workspace(workspace_root)
        file_count = sum(1 for p in root.rglob("*") if p.is_file())
        return WorkspaceMetadata(
            root_path=root,
            exists=True,
            is_git_repo=(root / ".git").exists(),
            file_count=file_count,
        )

    def remove_workspace(self, workspace_root: Path, *, confirm: bool = False) -> None:
        if not confirm:
            raise WorkspaceError("Explicit confirm=True is required to remove a workspace.")
        root = self.validate_workspace(workspace_root)
        shutil.rmtree(root)
