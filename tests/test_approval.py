"""P3 测试：人工审批（HITL）挂起、approve 继续与 reject 分支。"""

from __future__ import annotations

import pytest

from workflow_engine.config import load_settings
from workflow_engine.engine.service import WorkflowService
from workflow_engine.models.approval import ApprovalDecision
from workflow_engine.models.execution import RunStatus, StepStatus
from workflow_engine.store.base import ConflictError, NotFoundError
from tests.conftest import TEST_DB_URL, TEST_SCHEMA, make_test_store
from workflow_engine.trace import TraceWriter

APPROVAL_YAML = """
name: hitl_flow
steps:
  - id: prepare
    type: tool
    params: {tool: add, args: {a: 2, b: 3}}
  - id: approve_gate
    type: approval
    name: 发布审批
    params:
      title: 确认发布
      prompt: "结果 {{ steps.prepare.output.sum }} 是否正确?"
  - id: publish
    type: tool
    params: {tool: add, args: {a: 100, b: 1}}
"""

REJECT_BRANCH_YAML = """
name: hitl_reject_branch
steps:
  - id: approve_gate
    type: approval
    params: {title: 确认}
    reject_target: rollback
  - id: deploy
    type: tool
    params: {tool: add, args: {a: 1, b: 1}}
  - id: rollback
    type: tool
    params: {tool: add, args: {a: -1, b: -1}}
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
async def test_approval_step_suspends_run(tmp_path) -> None:
    """执行到审批步骤时挂起：运行 SUSPENDED、步骤 WAITING_APPROVAL、审批待决。"""
    service = await _build_service(tmp_path)
    record = await service.register_workflow_text(APPROVAL_YAML)
    run = await service.start_run(record.id)

    assert run.status == RunStatus.SUSPENDED
    assert run.current_step == "approve_gate"
    assert run.finished_at is None

    steps = {s.step_id: s for s in await service.list_step_runs(run.run_id)}
    assert steps["prepare"].status == StepStatus.COMPLETED
    assert steps["approve_gate"].status == StepStatus.WAITING_APPROVAL
    assert "publish" not in steps

    pending = await service.store.get_pending_approval(run.run_id, "approve_gate")
    assert pending is not None
    assert pending.title == "确认发布"
    assert "5" in (pending.prompt or "")
    await service.close()


@pytest.mark.asyncio
async def test_approve_wakes_and_completes_workflow(tmp_path) -> None:
    """提交 approve 后唤醒运行并执行后续步骤直至完成。"""
    service = await _build_service(tmp_path)
    record = await service.register_workflow_text(APPROVAL_YAML)
    run = await service.start_run(record.id)
    assert run.status == RunStatus.SUSPENDED

    resumed = await service.submit_approval(
        run.run_id, "approve_gate", ApprovalDecision.APPROVE,
        comment="没问题", approver="alice",
    )
    assert resumed.status == RunStatus.COMPLETED
    assert resumed.finished_at is not None

    steps = {s.step_id: s for s in await service.list_step_runs(run.run_id)}
    assert steps["approve_gate"].status == StepStatus.COMPLETED
    assert steps["publish"].status == StepStatus.COMPLETED
    assert steps["publish"].output_json == {"sum": 101}
    assert steps["approve_gate"].output_json["decision"] == "approve"

    approvals = await service.list_approvals(run.run_id)
    assert len(approvals) == 1 and approvals[0].resolved
    assert approvals[0].approver == "alice"
    await service.close()


@pytest.mark.asyncio
async def test_reject_with_reject_target_runs_deny_branch(tmp_path) -> None:
    """提交 reject 且配置 reject_target 时跳到拒绝分支并完成。"""
    service = await _build_service(tmp_path)
    record = await service.register_workflow_text(REJECT_BRANCH_YAML)
    run = await service.start_run(record.id)
    assert run.status == RunStatus.SUSPENDED

    resumed = await service.submit_approval(run.run_id, "approve_gate", "reject")
    assert resumed.status == RunStatus.COMPLETED

    steps = {s.step_id: s for s in await service.list_step_runs(run.run_id)}
    assert steps["approve_gate"].status == StepStatus.REJECTED
    assert "rollback" in steps and "deploy" not in steps
    assert steps["rollback"].output_json == {"sum": -2}
    await service.close()


@pytest.mark.asyncio
async def test_reject_without_target_fails_run(tmp_path) -> None:
    """reject 且无拒绝分支时运行标记 FAILED。"""
    service = await _build_service(tmp_path)
    record = await service.register_workflow_text(APPROVAL_YAML)
    run = await service.start_run(record.id)

    failed = await service.submit_approval(run.run_id, "approve_gate", "reject")
    assert failed.status == RunStatus.FAILED
    assert "reject_target" in (failed.error or "")

    steps = {s.step_id: s for s in await service.list_step_runs(run.run_id)}
    assert steps["approve_gate"].status == StepStatus.REJECTED
    assert "publish" not in steps
    await service.close()


@pytest.mark.asyncio
async def test_approval_errors(tmp_path) -> None:
    """非法决策、非挂起状态、缺失待决审批均报错。"""
    service = await _build_service(tmp_path)
    record = await service.register_workflow_text(APPROVAL_YAML)
    run = await service.start_run(record.id)

    with pytest.raises(ValueError, match="非法审批决策"):
        await service.submit_approval(run.run_id, "approve_gate", "maybe")

    with pytest.raises(NotFoundError):
        await service.submit_approval(run.run_id, "no_such_step", "approve")

    await service.submit_approval(run.run_id, "approve_gate", "approve")
    with pytest.raises(ConflictError, match="SUSPENDED"):
        await service.submit_approval(run.run_id, "approve_gate", "approve")

    with pytest.raises(NotFoundError):
        await service.submit_approval("run_missing0000000000", "approve_gate", "approve")
    await service.close()


@pytest.mark.asyncio
async def test_approval_events_written_to_trace(tmp_path) -> None:
    """审批挂起与决策均写入 approval Trace 事件。"""
    service = await _build_service(tmp_path)
    record = await service.register_workflow_text(APPROVAL_YAML)
    run = await service.start_run(record.id)
    await service.submit_approval(run.run_id, "approve_gate", "approve", comment="ok")

    events = service.trace.read_events(trace_id=run.trace_id)
    approval_events = [e for e in events if e["kind"] == "approval"]
    assert len(approval_events) == 2
    assert approval_events[0]["status"] == "suspended"
    assert approval_events[0]["attrs"]["decision"] is None
    assert approval_events[1]["attrs"]["decision"] == "approve"
    await service.close()


@pytest.mark.asyncio
async def test_run_detail_exposes_pending_approval(tmp_path) -> None:
    """运行详情返回待决审批（供 API 查询使用）。"""
    service = await _build_service(tmp_path)
    record = await service.register_workflow_text(APPROVAL_YAML)
    run = await service.start_run(record.id)
    detail = await service.run_detail(run.run_id)
    assert detail["run"]["status"] == "SUSPENDED"
    assert len(detail["pending_approvals"]) == 1
    assert detail["pending_approvals"][0]["step_id"] == "approve_gate"
    await service.close()
