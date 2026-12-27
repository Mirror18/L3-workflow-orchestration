"""P3 测试：3 步工作流端到端串行执行、状态落库与上下文回填。"""

from __future__ import annotations

import pytest

from workflow_engine.config import load_settings
from workflow_engine.engine.service import WorkflowService
from workflow_engine.models.execution import RunStatus, StepStatus
from tests.conftest import TEST_DB_URL, TEST_SCHEMA, make_test_store
from workflow_engine.trace import TraceWriter

THREE_STEP_YAML = """
name: three_steps
version: "1"
steps:
  - id: s1
    type: tool
    params:
      tool: add
      args: {a: 1, b: 2}
  - id: s2
    type: condition
    expression: "steps.s1.output.sum == 3"
    params:
      on_true: s3
      on_false: END
  - id: s3
    type: tool
    params:
      tool: add
      args:
        a: "{{ steps.s1.output.sum }}"
        b: 10
"""


async def _build_service(tmp_path) -> WorkflowService:
    settings = load_settings(env={
        "DATABASE_URL": TEST_DB_URL, "AICODING_L3_DB_SCHEMA": TEST_SCHEMA,
        "AICODING_TRACE_DIR": str(tmp_path / "traces"),
    })
    service = WorkflowService(settings=settings,
                              store=make_test_store(),
                              trace_writer=TraceWriter(tmp_path / "traces"))
    await service.initialize()
    return service


@pytest.mark.asyncio
async def test_three_step_workflow_completes(tmp_path) -> None:
    """3 步工作流（含条件分支）从头到尾完成。"""
    service = await _build_service(tmp_path)
    record = await service.register_workflow_text(THREE_STEP_YAML)
    run = await service.start_run(record.id, inputs={"x": 1})

    assert run.status == RunStatus.COMPLETED
    assert run.finished_at is not None
    assert run.error is None

    steps = await service.list_step_runs(run.run_id)
    assert {s.step_id for s in steps} == {"s1", "s2", "s3"}
    assert all(s.status == StepStatus.COMPLETED for s in steps)

    assert run.context["steps"]["s1"]["output"]["sum"] == 3
    assert run.context["steps"]["s3"]["output"]["sum"] == 13
    await service.close()


@pytest.mark.asyncio
async def test_condition_false_branch_skips_second_target(tmp_path) -> None:
    """条件为假时走 on_false，未命中分支的步骤不执行。"""
    service = await _build_service(tmp_path)
    yaml_text = """
name: branch_false
steps:
  - id: s1
    type: tool
    params: {tool: add, args: {a: 1, b: 2}}
  - id: s2
    type: condition
    expression: "steps.s1.output.sum > 100"
    params: {on_true: t, on_false: f}
  - id: t
    type: tool
    params: {tool: add, args: {a: 100, b: 1}}
  - id: f
    type: tool
    params: {tool: add, args: {a: 5, b: 5}}
"""
    record = await service.register_workflow_text(yaml_text)
    run = await service.start_run(record.id)
    assert run.status == RunStatus.COMPLETED
    steps = await service.list_step_runs(run.run_id)
    executed = {s.step_id for s in steps}
    assert "t" not in executed
    assert executed == {"s1", "s2", "f"}
    await service.close()


@pytest.mark.asyncio
async def test_workflow_registration_updates_and_lists(tmp_path) -> None:
    """工作流注册、覆盖更新与列表查询。"""
    service = await _build_service(tmp_path)
    record = await service.register_workflow_text(THREE_STEP_YAML, workflow_id="wf_fixed")
    assert record.id == "wf_fixed"
    assert (await service.get_workflow("wf_fixed")) is not None
    assert len(await service.list_workflows()) == 1

    updated = await service.register_workflow_text(THREE_STEP_YAML, workflow_id="wf_fixed")
    assert updated.version == "1"
    assert len(await service.list_workflows()) == 1
    await service.close()


@pytest.mark.asyncio
async def test_invalid_yaml_rejected_on_registration(tmp_path) -> None:
    """注册非法 YAML/循环依赖工作流被拒绝。"""
    from workflow_engine.parser.yaml_parser import WorkflowParseError

    service = await _build_service(tmp_path)
    with pytest.raises(WorkflowParseError, match="循环依赖"):
        await service.register_workflow_text("""
name: cyc
steps:
  - id: a
    type: tool
    params: {tool: echo}
    next: b
  - id: b
    type: tool
    params: {tool: echo}
    next: a
""")
    await service.close()


@pytest.mark.asyncio
async def test_start_run_missing_workflow_raises(tmp_path) -> None:
    """启动不存在的工作流抛 NotFoundError。"""
    from workflow_engine.store.base import NotFoundError

    service = await _build_service(tmp_path)
    with pytest.raises(NotFoundError):
        await service.start_run("wf_missing")
    await service.close()


@pytest.mark.asyncio
async def test_trace_contains_run_and_step_events(tmp_path) -> None:
    """执行链路写入 workflow_run 与 workflow_step 事件且共享 trace_id。"""
    service = await _build_service(tmp_path)
    record = await service.register_workflow_text(THREE_STEP_YAML)
    run = await service.start_run(record.id)

    events = service.trace.read_events(trace_id=run.trace_id)
    kinds = [e["kind"] for e in events]
    assert "workflow_run" in kinds
    assert "workflow_step" in kinds
    run_events = [e for e in events if e["kind"] == "workflow_run"]
    assert any(e["status"] == "completed" for e in run_events)
    assert all(e["trace_id"] == run.trace_id for e in events)
    await service.close()
