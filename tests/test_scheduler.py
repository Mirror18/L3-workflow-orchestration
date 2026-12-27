"""P5 测试：Cron 表达式解析、下次触发计算与调度触发记录。"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from workflow_engine.config import load_settings
from workflow_engine.engine.service import WorkflowService
from workflow_engine.models.execution import RunStatus
from workflow_engine.scheduler.cron import (
    CronScheduler,
    ScheduleError,
    compute_next_run,
    is_due,
    validate_cron,
)
from tests.conftest import TEST_DB_URL, TEST_SCHEMA, make_test_store
from workflow_engine.trace import TraceWriter


def test_validate_cron_accepts_standard_expressions() -> None:
    """标准 5 字段 cron 表达式校验通过。"""
    for expr in ("*/5 * * * *", "0 0 * * *", "30 9 * * 1-5", "0 12 1 * *"):
        assert validate_cron(expr) == expr


@pytest.mark.parametrize("bad", ["", "   ", "not-a-cron", "* * *", "99 * * * *"])
def test_validate_cron_rejects_invalid(bad: str) -> None:
    """非法 cron 表达式抛 ScheduleError。"""
    with pytest.raises(ScheduleError):
        validate_cron(bad)


def test_compute_next_run_is_utc_and_future() -> None:
    """下一次触发时间是未来的 UTC ISO 格式。"""
    base = datetime(2026, 12, 27, 0, 0, 0, tzinfo=UTC)
    nxt = compute_next_run("*/5 * * * *", base=base)
    assert nxt == "2026-12-27T00:05:00Z"
    hourly = compute_next_run("0 * * * *", base=base)
    assert hourly == "2026-12-27T01:00:00Z"


def test_is_due_logic() -> None:
    """is_due 判断：未到期 False、到期 True、暂停 False。"""
    from workflow_engine.models.schedule import ScheduleRecord

    record = ScheduleRecord(workflow_id="wf", cron_expr="*/5 * * * *",
                            next_run_at="2026-12-27T00:05:00Z")
    before = datetime(2026, 12, 27, 0, 4, 0, tzinfo=UTC)
    after = datetime(2026, 12, 27, 0, 6, 0, tzinfo=UTC)
    assert is_due(record, now=before) is False
    assert is_due(record, now=after) is True

    record.is_active = False
    assert is_due(record, now=after) is False


async def _build(tmp_path):
    settings = load_settings(env={
        "DATABASE_URL": TEST_DB_URL, "AICODING_L3_DB_SCHEMA": TEST_SCHEMA,
        "AICODING_TRACE_DIR": str(tmp_path / "traces"),
        "AICODING_RETRY_BACKOFF_SECONDS": "0",
    })
    service = WorkflowService(settings=settings,
                              store=make_test_store(),
                              trace_writer=TraceWriter(tmp_path / "traces"))
    await service.initialize()
    scheduler = CronScheduler(
        service.store,
        trigger=lambda wf_id, inputs: service.start_run(wf_id, inputs=inputs),
    )
    return service, scheduler


@pytest.mark.asyncio
async def test_register_activate_pause_schedule(tmp_path) -> None:
    """调度注册、激活、暂停与列表。"""
    service, scheduler = await _build(tmp_path)
    await service.register_workflow_text("""
name: sched_wf
steps:
  - id: s1
    type: tool
    params: {tool: echo}
""", workflow_id="wf_sched")

    record = await scheduler.register("wf_sched", "*/10 * * * *", inputs={"k": 1})
    assert record.is_active is True
    assert record.next_run_at is not None
    assert len(await scheduler.list(active_only=True)) == 1

    paused = await scheduler.pause(record.schedule_id)
    assert paused.is_active is False
    assert len(await scheduler.list(active_only=True)) == 0

    activated = await scheduler.activate(record.schedule_id)
    assert activated.is_active is True
    assert activated.next_run_at is not None

    with pytest.raises(ScheduleError):
        await scheduler.activate("sch_missing")
    with pytest.raises(ScheduleError):
        await scheduler.pause("sch_missing")
    with pytest.raises(ScheduleError):
        await scheduler.register("wf_sched", "bad cron")
    await service.close()


@pytest.mark.asyncio
async def test_fire_schedule_triggers_workflow_and_records(tmp_path) -> None:
    """触发调度：运行工作流、记录 last_run_at 并推进 next_run_at。"""
    service, scheduler = await _build(tmp_path)
    await service.register_workflow_text("""
name: sched_wf
steps:
  - id: s1
    type: tool
    params: {tool: echo}
""", workflow_id="wf_sched")

    record = await scheduler.register("wf_sched", "*/5 * * * *", inputs={"a": 1})
    result = await scheduler.fire(record)
    assert result["run_id"] is not None
    assert result["status"] == RunStatus.COMPLETED.value
    assert result["triggered_at"] is not None

    updated = await scheduler.get(record.schedule_id)
    assert updated is not None
    assert updated.last_run_at == result["triggered_at"]
    assert updated.next_run_at == result["next_run_at"]

    runs = await service.list_runs(workflow_id="wf_sched")
    assert len(runs) == 1
    assert runs[0].context["inputs"] == {"a": 1}
    await service.close()


@pytest.mark.asyncio
async def test_tick_fires_due_schedules_only(tmp_path) -> None:
    """tick 只触发已到期且处于活跃状态的调度。"""
    service, scheduler = await _build(tmp_path)
    await service.register_workflow_text("""
name: tick_wf
steps:
  - id: s1
    type: tool
    params: {tool: echo}
""", workflow_id="wf_tick")

    due = await scheduler.register("wf_tick", "* * * * *")
    paused = await scheduler.register("wf_tick", "* * * * *")
    await scheduler.pause(paused.schedule_id)

    now = datetime(2099, 1, 1, 0, 0, 0, tzinfo=UTC)
    fired = await scheduler.tick(now=now)
    assert len(fired) == 1
    assert fired[0]["schedule_id"] == due.schedule_id

    # 再次 tick（同 now）：next_run_at 已推进到未来，不应重复触发
    fired_again = await scheduler.tick(now=now)
    assert len(fired_again) == 0
    await service.close()


@pytest.mark.asyncio
async def test_scheduler_background_loop_start_stop(tmp_path) -> None:
    """后台轮询任务可启动与停止。"""
    import asyncio

    service, scheduler = await _build(tmp_path)
    scheduler.poll_interval = 0.01
    await scheduler.start()
    await asyncio.sleep(0.05)
    await scheduler.stop()
    assert scheduler._task is None
    await service.close()
