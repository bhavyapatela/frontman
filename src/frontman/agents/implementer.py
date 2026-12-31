from pathlib import Path

from pydantic import BaseModel, Field

from frontman.agents.base import BaseAgent
from frontman.agents.context import ContextManager
from frontman.agents.contracts import (
    AgentError,
    AgentRole,
    AgentStatus,
    ErrorCategory,
    FileEdit,
    ImplementerInput,
    ImplementerOutput,
)
from frontman.llm.budget import BudgetedLLMClient
from frontman.llm.contracts import LLMMessage, MessageRole
from frontman.llm.provider import LLMProvider
from frontman.workspace.manager import WorkspaceBoundaryError, WorkspaceError, WorkspaceManager
from frontman.workspace.runner import CommandRunner
from frontman.workspace.safety import scan_prompt_injection
from frontman.workspace.worktree import GitWorktreeManager, WorktreeError


class _ImplementerPayload(BaseModel):
    changed_files: list[str]
    summary: str
    blockers: list[str]
    file_edits: list[FileEdit] = Field(default_factory=list)
    edits: list[FileEdit] = Field(default_factory=list)


class ImplementerAgent(BaseAgent):
    def __init__(
        self,
        llm: LLMProvider | BudgetedLLMClient,
        *,
        workspace_manager: WorkspaceManager | None = None,
        worktree_manager: GitWorktreeManager | None = None,
        command_runner: CommandRunner | None = None,
        max_repairs: int = 1,
        context_manager: ContextManager | None = None,
    ) -> None:
        super().__init__(
            AgentRole.IMPLEMENTER,
            llm,
            max_repairs=max_repairs,
            context_manager=context_manager,
        )
        self._workspace_manager = workspace_manager
        self._worktree_manager = worktree_manager
        self._command_runner = command_runner

    async def run(self, agent_input: ImplementerInput) -> ImplementerOutput:
        started_at = self.start_timer()
        instruction_markers = scan_prompt_injection(agent_input.instructions)
        if instruction_markers:
            reason = f"Prompt injection detected in instructions: {', '.join(instruction_markers)}"
            return ImplementerOutput(
                status=AgentStatus.BLOCKED,
                metadata=self.build_metadata(started_at),
                blockers=[reason],
                errors=[
                    AgentError(
                        category=ErrorCategory.EXECUTION_FAILURE,
                        message=reason,
                        recoverable=False,
                        details={"markers": instruction_markers},
                    )
                ],
            )

        criteria = "\n".join(f"- {c.id}: {c.description}" for c in agent_input.acceptance_criteria)
        prompt_parts = [
            f"Task: {agent_input.task_id}",
            f"Worktree: {agent_input.worktree_path}",
            f"Instructions: {agent_input.instructions}",
            f"Acceptance Criteria:\n{criteria}",
        ]
        context_block = self.format_context(agent_input.context)
        if context_block:
            prompt_parts.append(context_block)

        outcome = await self.invoke_structured(
            messages=[
                LLMMessage(
                    role=MessageRole.SYSTEM,
                    content=(
                        "You are FRONTMAN Implementer. Return JSON matching _ImplementerPayload."
                    ),
                ),
                LLMMessage(role=MessageRole.USER, content="\n".join(prompt_parts)),
            ],
            response_schema=_ImplementerPayload,
            context=agent_input.context,
        )
        if outcome.error is not None or outcome.parsed is None:
            return ImplementerOutput(
                status=AgentStatus.FAILED,
                metadata=outcome.metadata,
                errors=[outcome.error] if outcome.error is not None else [],
            )

        parsed = outcome.parsed
        edits = [*parsed.file_edits, *parsed.edits]

        content_markers = scan_prompt_injection(parsed.summary)
        for edit in edits:
            content_markers.extend(scan_prompt_injection(edit.content))
        if content_markers:
            unique_markers = list(dict.fromkeys(content_markers))
            reason = f"Prompt injection detected in generated edits: {', '.join(unique_markers)}"
            return ImplementerOutput(
                status=AgentStatus.BLOCKED,
                metadata=outcome.metadata,
                blockers=[reason],
                errors=[
                    AgentError(
                        category=ErrorCategory.EXECUTION_FAILURE,
                        message=reason,
                        recoverable=False,
                        details={"markers": unique_markers},
                    )
                ],
            )

        status = AgentStatus.BLOCKED if parsed.blockers else AgentStatus.SUCCEEDED
        applied_edits: list[FileEdit] = []
        commit_sha: str | None = None
        changed_files = list(parsed.changed_files)
        worktree_root = Path(agent_input.worktree_path)

        if status == AgentStatus.SUCCEEDED and edits and self._workspace_manager is not None:
            try:
                self._workspace_manager.validate_workspace(worktree_root)
                for edit in edits:
                    target = self._workspace_manager.resolve_path(worktree_root, edit.path)
                    if edit.action in {"create", "update"}:
                        self._workspace_manager.write_file(
                            worktree_root,
                            edit.path,
                            edit.content,
                            overwrite=True,
                        )
                    elif edit.action == "delete" and target.is_file():
                        target.unlink()
                    applied_edits.append(edit)
                    if edit.path not in changed_files:
                        changed_files.append(edit.path)
            except WorkspaceBoundaryError as exc:
                return ImplementerOutput(
                    status=AgentStatus.BLOCKED,
                    metadata=outcome.metadata,
                    changed_files=changed_files,
                    summary=parsed.summary,
                    blockers=[str(exc)],
                    applied_edits=applied_edits,
                    errors=[self.build_error(exc)],
                )
            except WorkspaceError as exc:
                return ImplementerOutput(
                    status=AgentStatus.FAILED,
                    metadata=outcome.metadata,
                    changed_files=changed_files,
                    summary=parsed.summary,
                    blockers=parsed.blockers,
                    applied_edits=applied_edits,
                    errors=[self.build_error(exc)],
                )

        if (
            status == AgentStatus.SUCCEEDED
            and self._worktree_manager is not None
            and (applied_edits or self._workspace_manager is not None)
        ):
            summary_line = parsed.summary.strip().splitlines()[0] if parsed.summary.strip() else ""
            commit_msg = f"feat(task-{agent_input.task_id}): {summary_line[:72] or 'apply edits'}"
            try:
                commit_sha = self._worktree_manager.commit_changes(worktree_root, commit_msg)
            except WorktreeError as exc:
                return ImplementerOutput(
                    status=AgentStatus.FAILED,
                    metadata=outcome.metadata,
                    changed_files=changed_files,
                    summary=parsed.summary,
                    blockers=parsed.blockers,
                    applied_edits=applied_edits,
                    errors=[
                        AgentError(
                            category=ErrorCategory.TOOL_FAILURE,
                            message=str(exc),
                            recoverable=False,
                        )
                    ],
                )

        return ImplementerOutput(
            status=status,
            metadata=outcome.metadata,
            changed_files=changed_files,
            summary=parsed.summary,
            blockers=parsed.blockers,
            applied_edits=applied_edits,
            commit_sha=commit_sha,
        )
