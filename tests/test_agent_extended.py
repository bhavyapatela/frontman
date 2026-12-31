from pathlib import Path
from uuid import uuid4

import pytest

from frontman.agents import (
    AgentContext,
    AgentStatus,
    ArtifactReference,
    ArtifactType,
    ContextManager,
    ErrorCategory,
    PlannerAgent,
    PlannerInput,
    TaskDraft,
    TaskPlannerAgent,
    TaskPlannerInput,
    validate_task_dag,
)
from frontman.agents.task_planner import _TaskPlanPayload
from frontman.llm.budget import TokenBudgetExceeded
from frontman.llm.errors import LLMTimeoutError
from frontman.llm.mock_provider import DeterministicMockProvider


def test_context_manager_blocks_secrets_and_bounds_snippets(tmp_path: Path) -> None:
    (tmp_path / ".env").write_text("SECRET=should_never_be_read", encoding="utf-8")
    (tmp_path / ".env.local").write_text("LOCAL=secret", encoding="utf-8")
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "secrets.yaml").write_text("token: secret", encoding="utf-8")
    (tmp_path / "keys").mkdir()
    (tmp_path / "keys" / "id_rsa").write_text("keydata", encoding="utf-8")
    (tmp_path / "keys" / "server.pem").write_text("pemdata", encoding="utf-8")
    (tmp_path / "keys" / "app.key").write_text("keydata", encoding="utf-8")
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "config").write_text("[core]", encoding="utf-8")

    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.py").write_text("a" * 120, encoding="utf-8")
    (tmp_path / "src" / "b.py").write_text("b" * 120, encoding="utf-8")

    manager = ContextManager(max_context_chars=150, max_snippet_chars=80)
    artifact = ArtifactReference(
        artifact_id=uuid4(),
        artifact_type=ArtifactType.SPEC,
        version=1,
        checksum="sha256:spec",
        summary="Core API spec",
    )
    ctx = manager.build_context(
        project_id=uuid4(),
        artifact_refs=[artifact],
        scoped_files=[
            ".env",
            ".env.local",
            "config/secrets.yaml",
            "keys/id_rsa",
            "keys/server.pem",
            "keys/app.key",
            ".git/config",
            "../outside.py",
            "src/a.py",
            "src/b.py",
        ],
        workspace_root=tmp_path,
        provenance="test-context",
    )

    assert ctx.scoped_files == ["src/a.py", "src/b.py"]
    assert set(ctx.blocked_files) == {
        ".env",
        ".env.local",
        "config/secrets.yaml",
        "keys/id_rsa",
        "keys/server.pem",
        "keys/app.key",
        ".git/config",
        "../outside.py",
    }
    assert sum(len(v) for v in ctx.file_snippets.values()) <= 150
    assert len(ctx.file_snippets["src/a.py"]) <= 80
    assert "should_never_be_read" not in str(ctx.file_snippets)

    rendered = manager.format_context_for_prompt(ctx, max_chars=250)
    assert "Core API spec" in rendered
    assert "src/a.py" in rendered
    assert len(rendered) <= 250


def test_validate_task_dag_detects_cycles_duplicates_and_unknown_deps() -> None:
    cyclic = [
        TaskDraft(
            key="a",
            title="A",
            description="Task A",
            acceptance_criteria="Done",
            depends_on=["b"],
        ),
        TaskDraft(
            key="b",
            title="B",
            description="Task B",
            acceptance_criteria="Done",
            depends_on=["a"],
        ),
    ]
    cycle_errors = validate_task_dag(cyclic)
    assert len(cycle_errors) == 1
    assert "cycle" in cycle_errors[0].lower()

    invalid = [
        TaskDraft(
            key="t1",
            title="T1",
            description="One",
            acceptance_criteria="Done",
            depends_on=["t1", "missing"],
        ),
        TaskDraft(
            key="t1",
            title="T1 dup",
            description="Dup",
            acceptance_criteria="Done",
        ),
    ]
    errors = validate_task_dag(invalid)
    assert any("Duplicate" in err for err in errors)
    assert any("itself" in err for err in errors)
    assert any("unknown" in err for err in errors)


@pytest.mark.asyncio
async def test_task_planner_fails_on_cycle_and_base_agent_repairs_or_wraps_errors() -> None:
    ctx = AgentContext(project_id=uuid4())
    cyclic_provider = DeterministicMockProvider(
        responses=[
            _TaskPlanPayload(
                tasks=[
                    TaskDraft(
                        key="x",
                        title="X",
                        description="X",
                        acceptance_criteria="Done",
                        depends_on=["y"],
                    ),
                    TaskDraft(
                        key="y",
                        title="Y",
                        description="Y",
                        acceptance_criteria="Done",
                        depends_on=["x"],
                    ),
                ]
            )
        ]
    )
    tp = TaskPlannerAgent(cyclic_provider)
    tp_out = await tp.run(TaskPlannerInput(context=ctx, instructions="Plan tasks"))
    assert tp_out.status == AgentStatus.FAILED
    assert tp_out.errors[0].category == ErrorCategory.INVALID_OUTPUT

    # BaseAgent repairs malformed first response using complete_with_repair
    repair_provider = DeterministicMockProvider(
        responses=[
            "not valid json at all",
            {
                "functional_requirements": ["FR1"],
                "non_functional_requirements": [],
                "missing_information": [],
                "assumptions": [],
                "risks": [],
            },
        ]
    )
    planner = PlannerAgent(repair_provider, max_repairs=1)
    repaired_out = await planner.run(
        PlannerInput(context=ctx, instructions="Plan", raw_idea="Build CLI")
    )
    assert repaired_out.status == AgentStatus.SUCCEEDED
    assert len(repair_provider.requests) == 2

    # BaseAgent converts TokenBudgetExceeded and LLMTimeoutError to structured AgentError
    budget_provider = DeterministicMockProvider(responses=[TokenBudgetExceeded("Out of budget")])
    budget_out = await PlannerAgent(budget_provider).run(
        PlannerInput(context=ctx, instructions="Plan", raw_idea="Build CLI")
    )
    assert budget_out.status == AgentStatus.FAILED
    assert budget_out.errors[0].category == ErrorCategory.TOKEN_LIMIT_EXHAUSTED
    assert budget_out.errors[0].recoverable is False

    timeout_provider = DeterministicMockProvider(
        responses=[LLMTimeoutError("Timed out", provider="groq")]
    )
    timeout_out = await PlannerAgent(timeout_provider).run(
        PlannerInput(context=ctx, instructions="Plan", raw_idea="Build CLI")
    )
    assert timeout_out.status == AgentStatus.FAILED
    assert timeout_out.errors[0].category == ErrorCategory.TIMEOUT
    assert timeout_out.errors[0].recoverable is True
