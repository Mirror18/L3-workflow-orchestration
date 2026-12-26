"""P1 存储层测试：SQLite 全量 CRUD、事务 Checkpoint 与并发状态更新原子性。

PostgreSQL 测试为条件执行：设置 `AICODING_TEST_POSTGRES_URL` 时启用。
"""

from __future__ import annotations

from pathlib import Path

import pytest


from workflow_engine.models.approval import ApprovalDecision, ApprovalRequest
from workflow_engine.models.common import utc_now_iso
from workflow_engine.models.execution import RunStatus, StepRun, StepStatus, WorkflowRun
from workflow_engine.models.idempotency import IdempotencyRecord, IdempotencyStatus
from workflow_engine.models.schedule import ScheduleRecord
from workflow_engine.models.workflow import WorkflowRecord, WorkflowSpec
from workflow_engine.store.base import ConflictError, NotFoundError
from workflow_engine.store.sqlite import SQLiteStore


def _workflow_record(workflow_id: str = "wf_demo") -> WorkflowRecord:
    spec = WorkflowSpec(name="demo", steps=[{"id": "s1", "type": "llm"}])
    now = utc_now_iso()
    return WorkflowRecord(
        id=workflow_id,
        name=spec.name,
        version=spec.version,
        spec_json=spec.model_dump(mode="json"),
        created_at=now,
        updated_at=now,
    )


# --------------------------- workflows ---------------------------


@pytest.mark.asyncio
async def test_workflow_save_and_get(store: SQLiteStore) -> None:
    """工作流定义保存、覆盖更新与查询。"""
    record = _workflow_record()
    await store.save_workflow(record)
    loaded = await store.get_workflow(record.id)
    assert loaded is not None
    assert loaded.name == "demo"
    assert loaded.spec_json["steps"][0]["id"] == "s1"

    record.version = "2"
    await store.save_workflow(record)
    updated = await store.get_workflow(record.id)
    assert updated is not None and updated.version == "2"
    assert len(await store.list_workflows()) == 1


# --------------------------- runs & steps ---------------------------


@pytest.mark.asyncio
async def test_run_create_update_and_list(store: SQLiteStore) -> None:
    """运行实例创建、状态更新与按状态过滤。"""
    run = WorkflowRun(workflow_id="wf_demo", workflow_name="demo")
    await store.create_run(run)
    loaded = await store.get_run(run.run_id)
    assert loaded is not None
    assert loaded.status == RunStatus.PENDING
    assert loaded.trace_id == run.trace_id

    await store.update_run_status(
        run.run_id, RunStatus.RUNNING.value, current_step="s1", started_at=utc_now_iso()
    )
    loaded = await store.get_run(run.run_id)
    assert loaded is not None
    assert loaded.status == RunStatus.RUNNING
    assert loaded.current_step == "s1"

    assert len(await store.list_runs(status=RunStatus.RUNNING.value)) == 1
    assert len(await store.list_runs(status=RunStatus.COMPLETED.value)) == 0

    with pytest.raises(NotFoundError):
        await store.update_run_status("run_missing", RunStatus.RUNNING.value)


@pytest.mark.asyncio
async def test_step_run_save_attempts_and_latest(store: SQLiteStore) -> None:
    """步骤记录多次 attempt 保存与最新记录查询。"""
    run = WorkflowRun(workflow_id="wf_demo")
    await store.create_run(run)

    first = StepRun(run_id=run.run_id, step_id="s1", step_type="llm", attempt=0,
                    status=StepStatus.FAILED, error="boom")
    await store.save_step_run(first)
    second = StepRun(run_id=run.run_id, step_id="s1", step_type="llm", attempt=1,
                     status=StepStatus.COMPLETED, output_json={"answer": "ok"},
                     next_step="s2")
    await store.save_step_run(second)

    all_steps = await store.list_step_runs(run.run_id)
    assert len(all_steps) == 2
    latest = await store.latest_step_run(run.run_id, "s1")
    assert latest is not None and latest.attempt == 1
    assert latest.output_json == {"answer": "ok"}
    assert latest.next_step == "s2"

    got = await store.get_step_run(second.step_run_id)
    assert got is not None and got.status == StepStatus.COMPLETED


@pytest.mark.asyncio
async def test_checkpoint_writes_step_and_run_atomically(store: SQLiteStore) -> None:
    """Checkpoint 在同一事务内落库步骤结果并更新上下文。"""
    run = WorkflowRun(workflow_id="wf_demo")
    await store.create_run(run)
    run.status = RunStatus.RUNNING
    run.context = {"s1": {"answer": "hello"}}
    run.current_step = "s2"
    step = StepRun(run_id=run.run_id, step_id="s1", step_type="llm", attempt=0,
                   status=StepStatus.COMPLETED, output_json={"answer": "hello"})

    await store.checkpoint(run, step)

    reread_run = await store.get_run(run.run_id)
    assert reread_run is not None
    assert reread_run.context["s1"]["answer"] == "hello"
    assert reread_run.current_step == "s2"
    assert reread_run.status == RunStatus.RUNNING

    reread_step = await store.get_step_run(step.step_run_id)
    assert reread_step is not None and reread_step.status == StepStatus.COMPLETED


@pytest.mark.asyncio
async def test_checkpoint_rejects_unknown_run(store: SQLiteStore) -> None:
    """Checkpoint 对不存在的 run 不会偷偷写入（更新 0 行可见）。"""
    run = WorkflowRun(workflow_id="wf_demo", run_id="run_unknown0000001")
    with pytest.raises(Exception):
        await store.checkpoint(run, None)
    # SQLite 实现中 UPDATE 0 行不报错，但应确保没有创建记录
    assert await store.get_run("run_unknown0000001") is None


@pytest.mark.asyncio
async def test_concurrent_status_updates_atomic(store: SQLiteStore) -> None:
    """并发状态更新不丢失：10 个并发写入均成功且最终状态确定可达。"""
    import asyncio

    run = WorkflowRun(workflow_id="wf_demo")
    await store.create_run(run)

    async def write(stage: str) -> None:
        await store.update_run_status(
            run.run_id, RunStatus.RUNNING.value, current_step=stage
        )

    await asyncio.gather(*[write(f"s{i}") for i in range(10)])
    loaded = await store.get_run(run.run_id)
    assert loaded is not None
    assert loaded.status == RunStatus.RUNNING
    assert loaded.current_step in {f"s{i}" for i in range(10)}


@pytest.mark.asyncio
async def test_context_roundtrip_nested_types(store: SQLiteStore) -> None:
    """上下文支持嵌套字典/列表/数值/布尔。"""
    run = WorkflowRun(workflow_id="wf_demo")
    run.context = {"s1": {"items": [1, 2, 3], "ok": True, "nested": {"a": 1.5}}}
    await store.create_run(run)
    await store.update_run(run)
    loaded = await store.get_run(run.run_id)
    assert loaded is not None
    assert loaded.context == run.context


# --------------------------- approvals ---------------------------


@pytest.mark.asyncio
async def test_approval_lifecycle(store: SQLiteStore) -> None:
    """审批创建 → 待决查询 → 决策提交 → 重复提交冲突。"""
    request = ApprovalRequest(run_id="run_1", step_id="approve_gate",
                              title="确认发布", prompt="是否继续?",
                              payload={"version": "v1"})
    await store.create_approval(request)

    pending = await store.get_pending_approval("run_1", "approve_gate")
    assert pending is not None and pending.approval_id == request.approval_id

    resolved = await store.resolve_approval(
        request.approval_id, ApprovalDecision.APPROVE.value, comment="ok", approver="alice"
    )
    assert resolved.decision == ApprovalDecision.APPROVE
    assert resolved.comment == "ok" and resolved.resolved_at is not None
    assert await store.get_pending_approval("run_1", "approve_gate") is None

    with pytest.raises(ConflictError):
        await store.resolve_approval(request.approval_id, ApprovalDecision.REJECT.value)

    with pytest.raises(NotFoundError):
        await store.resolve_approval("ap_missing", ApprovalDecision.APPROVE.value)

    approvals = await store.list_approvals("run_1")
    assert len(approvals) == 1


# --------------------------- idempotency ---------------------------


@pytest.mark.asyncio
async def test_idempotency_acquire_commit_and_replay(store: SQLiteStore) -> None:
    """幂等键抢占 → 提交 → 重复抢占命中已缓存结果。"""
    record = IdempotencyRecord(idempotency_key="idem_run1_s1", run_id="run1", step_id="s1")
    assert await store.acquire_idempotency(record) is None

    with pytest.raises(ConflictError):
        await store.acquire_idempotency(record)

    await store.commit_idempotency(record.idempotency_key, {"result": 42})
    replay = await store.acquire_idempotency(record)
    assert replay is not None
    assert replay.status == IdempotencyStatus.COMPLETED
    assert replay.output_json == {"result": 42}


@pytest.mark.asyncio
async def test_idempotency_failed_key_can_be_reacquired(store: SQLiteStore) -> None:
    """FAILED 的幂等键可以重新抢占（重试场景）。"""
    record = IdempotencyRecord(idempotency_key="idem_run1_s2", run_id="run1", step_id="s2")
    await store.acquire_idempotency(record)
    await store.fail_idempotency(record.idempotency_key, "network error")
    failed = await store.get_idempotency(record.idempotency_key)
    assert failed is not None and failed.status == IdempotencyStatus.FAILED
    assert await store.acquire_idempotency(record) is None


# --------------------------- schedules ---------------------------


@pytest.mark.asyncio
async def test_schedule_crud(store: SQLiteStore) -> None:
    """定时调度记录创建、查询、更新与活跃过滤。"""
    schedule = ScheduleRecord(workflow_id="wf_demo", cron_expr="*/5 * * * *",
                              next_run_at="2026-12-27T00:05:00Z")
    await store.save_schedule(schedule)
    loaded = await store.get_schedule(schedule.schedule_id)
    assert loaded is not None and loaded.cron_expr == "*/5 * * * *"
    assert len(await store.list_schedules(active_only=True)) == 1

    schedule.is_active = False
    schedule.last_run_at = "2026-12-27T00:05:00Z"
    await store.update_schedule(schedule)
    assert len(await store.list_schedules(active_only=True)) == 0
    assert (await store.get_schedule(schedule.schedule_id)).is_active is False

    with pytest.raises(NotFoundError):
        await store.update_schedule(
            ScheduleRecord(schedule_id="sch_missing", workflow_id="wf", cron_expr="* * * * *")
        )


# --------------------------- memory / url factory ---------------------------


@pytest.mark.asyncio
async def test_create_store_from_url_sqlite(tmp_path: Path) -> None:
    """工厂函数按 URL 创建 SQLite Store 并自动建目录。"""
    from workflow_engine.store import create_store

    db_file = tmp_path / "sub" / "wf.db"
    store = create_store(f"sqlite:///{db_file}")
    assert isinstance(store, SQLiteStore)
    await store.initialize()
    run = WorkflowRun(workflow_id="wf_demo")
    await store.create_run(run)
    assert (await store.get_run(run.run_id)) is not None
    await store.close()


@pytest.mark.asyncio
async def test_create_store_rejects_unknown_scheme() -> None:
    """未知协议抛出 StoreError。"""
    from workflow_engine.store import StoreError, create_store

    with pytest.raises(StoreError):
        create_store("mysql://localhost/wf")


# --------------------------- optional PostgreSQL ---------------------------


@pytest.mark.asyncio
async def test_postgres_store_roundtrip() -> None:
    """条件测试：设置 AICODING_TEST_POSTGRES_URL 时验证真实 PostgreSQL 持久化。"""
    import os
    pg_url = os.environ.get("AICODING_TEST_POSTGRES_URL")
    if not pg_url:
        pytest.skip("未设置 AICODING_TEST_POSTGRES_URL，跳过 PostgreSQL 集成测试")
    from workflow_engine.store import create_store

    pg_store = create_store(pg_url)
    await pg_store.initialize()
    try:
        record = _workflow_record("wf_pg")
        await pg_store.save_workflow(record)
        assert (await pg_store.get_workflow("wf_pg")) is not None

        run = WorkflowRun(workflow_id="wf_pg")
        await pg_store.create_run(run)
        await pg_store.checkpoint(run, None)
        loaded = await pg_store.get_run(run.run_id)
        assert loaded is not None and loaded.run_id == run.run_id
    finally:
        await pg_store.close()
