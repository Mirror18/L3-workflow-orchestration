"""P3 测试：失败重试策略（次数、固定/指数退避）与超限停机。"""

from __future__ import annotations

import pytest

from workflow_engine.config import load_settings
from workflow_engine.engine.service import WorkflowService
from workflow_engine.models.execution import RunStatus, StepStatus
from workflow_engine.models.workflow import RetryPolicy, StepSpec, StepType
from tests.conftest import TEST_DB_URL, TEST_SCHEMA, make_test_store
from workflow_engine.trace import TraceWriter
from workflow_engine.steps.base import NonRetryableStepError


def test_retry_policy_delay_calculation() -> None:
    """固定退避与指数退避的等待时长计算。"""
    fixed = RetryPolicy(max_retries=3, backoff="fixed", backoff_seconds=2.0)
    assert fixed.delay_for(1) == 2.0
    assert fixed.delay_for(3) == 2.0
    assert fixed.delay_for(0) == 0.0

    expo = RetryPolicy(max_retries=4, backoff="exponential", backoff_seconds=1.0,
                       max_backoff_seconds=5.0)
    assert expo.delay_for(1) == 1.0
    assert expo.delay_for(2) == 2.0
    assert expo.delay_for(3) == 4.0
    assert expo.delay_for(4) == 5.0  # 被 max_backoff_seconds 截断


def test_retry_policy_validation() -> None:
    """非法退避方式被拒绝。"""
    with pytest.raises(Exception):
        RetryPolicy(backoff="linear")
    with pytest.raises(Exception):
        RetryPolicy(max_retries=-1)


async def _build_service(tmp_path, tools: dict | None = None) -> WorkflowService:
    settings = load_settings(env={
        "DATABASE_URL": TEST_DB_URL, "AICODING_L3_DB_SCHEMA": TEST_SCHEMA,
        "AICODING_TRACE_DIR": str(tmp_path / "traces"),
        "AICODING_RETRY_BACKOFF_SECONDS": "0",
    })
    service = WorkflowService(settings=settings,
                              store=make_test_store(),
                              trace_writer=TraceWriter(tmp_path / "traces"),
                              tools=tools or {})
    await service.initialize()
    return service


def _flaky_tool(counter: dict, fail_times: int):
    """构造前 N 次失败、之后成功的工具。"""
    async def tool(args: dict) -> dict:
        counter["calls"] = counter.get("calls", 0) + 1
        if counter["calls"] <= fail_times:
            raise RuntimeError(f"第 {counter['calls']} 次调用失败")
        return {"ok": True, "calls": counter["calls"]}
    return tool


@pytest.mark.asyncio
async def test_retry_succeeds_within_max_retries(tmp_path) -> None:
    """失败 2 次后第 3 次成功：max_retries=2 时工作流完成。"""
    counter: dict = {}
    service = await _build_service(tmp_path, tools={"flaky": _flaky_tool(counter, 2)})
    yaml_text = """
name: retry_ok
steps:
  - id: flaky_step
    type: tool
    params: {tool: flaky, idempotent: false}
    retry:
      max_retries: 2
      backoff: fixed
      backoff_seconds: 0
"""
    record = await service.register_workflow_text(yaml_text)
    run = await service.start_run(record.id)

    assert run.status == RunStatus.COMPLETED
    assert counter["calls"] == 3
    steps = await service.list_step_runs(run.run_id)
    last = await service.store.latest_step_run(run.run_id, "flaky_step")
    assert last is not None
    assert last.status == StepStatus.COMPLETED
    assert last.attempt == 2  # 重试复用同一条 step_run 记录，attempt 递增
    assert len(steps) == 1
    await service.close()


@pytest.mark.asyncio
async def test_retry_exhausted_marks_failed(tmp_path) -> None:
    """重试超限后步骤与运行均标记 FAILED。"""
    counter: dict = {}
    service = await _build_service(tmp_path, tools={"flaky": _flaky_tool(counter, 99)})
    yaml_text = """
name: retry_fail
steps:
  - id: flaky_step
    type: tool
    params: {tool: flaky, idempotent: false}
    retry:
      max_retries: 1
      backoff: fixed
      backoff_seconds: 0
"""
    record = await service.register_workflow_text(yaml_text)
    run = await service.start_run(record.id)

    assert run.status == RunStatus.FAILED
    assert counter["calls"] == 2  # 首次 + 1 次重试
    assert run.error and "失败" in run.error

    latest = await service.store.latest_step_run(run.run_id, "flaky_step")
    assert latest is not None
    assert latest.status == StepStatus.FAILED
    assert latest.attempt == 1
    await service.close()


@pytest.mark.asyncio
async def test_non_retryable_error_stops_immediately(tmp_path) -> None:
    """不可重试错误不消耗重试次数，立即停机。"""
    calls = {"count": 0}

    async def bad_tool(args: dict) -> dict:
        calls["count"] += 1
        raise NonRetryableStepError("参数非法")

    service = await _build_service(tmp_path, tools={"bad": bad_tool})
    yaml_text = """
name: non_retryable
steps:
  - id: bad_step
    type: tool
    params: {tool: bad, idempotent: false}
    retry:
      max_retries: 3
      backoff_seconds: 0
"""
    record = await service.register_workflow_text(yaml_text)
    run = await service.start_run(record.id)
    assert run.status == RunStatus.FAILED
    assert calls["count"] == 1
    await service.close()


@pytest.mark.asyncio
async def test_failed_step_can_be_manually_retried_by_resume(tmp_path) -> None:
    """超限失败后人工重跑：修复后 resume 能重新执行该步骤并完成。"""
    state = {"fail": True, "calls": 0}

    async def toggle_tool(args: dict) -> dict:
        state["calls"] += 1
        if state["fail"]:
            raise RuntimeError("下游暂不可用")
        return {"recovered": True}

    service = await _build_service(tmp_path, tools={"toggle": toggle_tool})
    yaml_text = """
name: manual_retry
steps:
  - id: gate
    type: tool
    params: {tool: toggle, idempotent: false}
    retry:
      max_retries: 0
"""
    record = await service.register_workflow_text(yaml_text)
    run = await service.start_run(record.id)
    assert run.status == RunStatus.FAILED

    state["fail"] = False
    resumed = await service.resume(run.run_id)
    assert resumed.status == RunStatus.COMPLETED
    assert state["calls"] == 2
    latest = await service.store.latest_step_run(run.run_id, "gate")
    assert latest is not None and latest.status == StepStatus.COMPLETED
    await service.close()


@pytest.mark.asyncio
async def test_step_timeout_is_retryable(tmp_path) -> None:
    """步骤超时按可重试处理。"""
    import asyncio

    async def slow_tool(args: dict) -> dict:
        await asyncio.sleep(0.5)
        return {"ok": True}

    service = await _build_service(tmp_path, tools={"slow": slow_tool})
    yaml_text = """
name: timeout_flow
steps:
  - id: slow_step
    type: tool
    timeout_seconds: 0.05
    params: {tool: slow, idempotent: false}
    retry:
      max_retries: 0
"""
    record = await service.register_workflow_text(yaml_text)
    run = await service.start_run(record.id)
    assert run.status == RunStatus.FAILED
    assert "超时" in (run.error or "")
    await service.close()
