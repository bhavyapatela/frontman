import fnmatch
from collections.abc import Sequence
from pathlib import Path
from uuid import UUID

from frontman.agents.contracts import AgentContext, ArtifactReference
from frontman.workspace.manager import (
    DEFAULT_SECRET_PATTERNS,
    WorkspaceBoundaryError,
    WorkspaceError,
    WorkspaceManager,
)

_TRUNCATION_MARKER = "\n...[truncated]"


class ContextManager:
    def __init__(
        self,
        workspace_manager: WorkspaceManager | None = None,
        *,
        max_context_chars: int = 16_000,
        max_snippet_chars: int = 4_000,
    ) -> None:
        if max_context_chars <= 0:
            raise ValueError("max_context_chars must be a positive integer.")
        if max_snippet_chars <= 0:
            raise ValueError("max_snippet_chars must be a positive integer.")
        self._workspace_manager = workspace_manager or WorkspaceManager()
        self._max_context_chars = max_context_chars
        self._max_snippet_chars = max_snippet_chars

    @property
    def max_context_chars(self) -> int:
        return self._max_context_chars

    @property
    def max_snippet_chars(self) -> int:
        return self._max_snippet_chars

    def is_blocked_path(self, relative_path: str) -> bool:
        if not relative_path or "\x00" in relative_path:
            return True
        candidate = Path(relative_path)
        if candidate.is_absolute() or candidate.drive or candidate.anchor:
            return True
        normalized = relative_path.replace("\\", "/")
        parts = [part for part in normalized.split("/") if part not in ("", ".")]
        depth = 0
        for part in parts:
            if part == "..":
                depth -= 1
                if depth < 0:
                    return True
                continue
            depth += 1
            lowered = part.lower()
            if any(fnmatch.fnmatch(lowered, pattern) for pattern in DEFAULT_SECRET_PATTERNS):
                return True
        return False

    def _truncate(self, text: str, limit: int) -> str:
        if len(text) <= limit:
            return text
        if limit <= len(_TRUNCATION_MARKER):
            return text[:limit]
        return text[: limit - len(_TRUNCATION_MARKER)] + _TRUNCATION_MARKER

    def build_context(
        self,
        *,
        project_id: UUID,
        task_id: UUID | None = None,
        artifact_refs: Sequence[ArtifactReference] = (),
        scoped_files: Sequence[str] = (),
        workspace_root: Path | None = None,
        provenance: str | None = None,
        max_context_chars: int | None = None,
    ) -> AgentContext:
        char_budget = (
            max_context_chars if max_context_chars is not None else self._max_context_chars
        )
        if char_budget <= 0:
            raise ValueError("max_context_chars must be a positive integer.")

        allowed_files: list[str] = []
        blocked_files: list[str] = []
        snippets: dict[str, str] = {}
        used_chars = 0
        seen_files: set[str] = set()

        for raw_rel in scoped_files:
            if raw_rel in seen_files:
                continue
            seen_files.add(raw_rel)

            if self.is_blocked_path(raw_rel):
                blocked_files.append(raw_rel)
                continue

            if workspace_root is not None:
                try:
                    resolved = self._workspace_manager.resolve_path(workspace_root, raw_rel)
                except WorkspaceBoundaryError:
                    blocked_files.append(raw_rel)
                    continue
                except WorkspaceError:
                    continue

                allowed_files.append(raw_rel)
                remaining = char_budget - used_chars
                if remaining > 0 and resolved.is_file():
                    try:
                        content = self._workspace_manager.read_file(workspace_root, raw_rel)
                    except WorkspaceBoundaryError:
                        allowed_files.pop()
                        blocked_files.append(raw_rel)
                        continue
                    except WorkspaceError:
                        continue

                    snippet_limit = min(self._max_snippet_chars, remaining)
                    snippet = self._truncate(content, snippet_limit)
                    snippets[raw_rel] = snippet
                    used_chars += len(snippet)
            else:
                allowed_files.append(raw_rel)

        return AgentContext(
            project_id=project_id,
            task_id=task_id,
            artifact_refs=list(artifact_refs),
            scoped_files=allowed_files,
            file_snippets=snippets,
            blocked_files=blocked_files,
            provenance=provenance,
        )

    def format_context_for_prompt(
        self,
        context: AgentContext,
        *,
        max_chars: int | None = None,
    ) -> str:
        budget = max_chars if max_chars is not None else self._max_context_chars
        if budget <= 0:
            raise ValueError("max_chars must be a positive integer.")

        sections: list[str] = []
        if context.artifact_refs:
            artifact_lines = [
                f"- {ref.artifact_type.value} v{ref.version} ({ref.checksum})"
                + (f": {ref.summary}" if ref.summary else "")
                for ref in context.artifact_refs
            ]
            sections.append("Artifacts:\n" + "\n".join(artifact_lines))

        safe_scoped = [p for p in context.scoped_files if not self.is_blocked_path(p)]
        if safe_scoped:
            sections.append("Scoped Files:\n" + "\n".join(f"- {path}" for path in safe_scoped))

        snippet_blocks: list[str] = []
        for path, snippet in context.file_snippets.items():
            if self.is_blocked_path(path):
                continue
            snippet_blocks.append(f"--- {path} ---\n{snippet}")
        if snippet_blocks:
            sections.append("File Snippets:\n" + "\n".join(snippet_blocks))

        if not sections:
            return ""
        combined = "\n\n".join(sections)
        return self._truncate(combined, budget)
