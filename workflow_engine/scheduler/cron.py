"""Cron 定时调度器：基于 croniter 计算调度计划并定时触发工作流。"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Any

from croniter import croniter

from workflow_engine.models.common import utc_now_iso
from workflow_engine.models.schedule import ScheduleRecord


class ScheduleError(ValueError):
    """Cron 表达式非法或调度操作失败。"""


def validate_cron(cron_expr: str) -> str:
    """校验 cron 表达式（5 字段标准格式）。

    Raises:
        ScheduleError: 表达式为空或非法。
    """
    if not cron_expr or not isinstance(cron_expr, str) or not cron_expr.strip():
        raise ScheduleError("cron_expr 不能为空")
    if not croniter.is_valid(cron_expr):
        raise ScheduleError(f"非法 cron 表达式: {cron_expr}")
    return cron_expr.strip()


def compute_next_run(cron_expr: str, *, base: datetime | None = None) -> str:
    """计算下一次触发时间（UTC ISO 8601）。"""
    validate_cron(cron_expr)
    reference = base or datetime.now(UTC)
    if reference.tzinfo is None:
        reference = reference.replace(tzinfo=UTC)
    nxt = croniter(cron_expr, reference).get_next(datetime)
    return nxt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def is_due(record: ScheduleRecord, *, now: datetime | None = None) -> bool:
    """判断调度是否到期需要触发。"""
    if not record.is_active:
        return False
    if not record.next_run_at:
        return False
    current = now or datetime.now(UTC)
    if current.tzinfo is None:
        current = current.replace(tzinfo=UTC)
    try:
        target = datetime.strptime(record.next_run_at, "%Y-%m-%dT%H:%M:%SZ").replace(
            tzinfo=UTC
        )
    except ValueError:
        return False
    return current >= target


class CronScheduler:
    """Cron 定时调度器（依赖显式注入的 Store 与触发回调）。"""

    def __init__(self, store: Any, *, trigger: Any | None = None,
                 enqueue: Any | None = None,
                 poll_interval: float = 1.0) -> None:
        self.store = store
        self.trigger = trigger
        self.enqueue = enqueue
        self.poll_interval = poll_interval
        self._task: asyncio.Task | None = None
        self._running = False

    async def register(self, workflow_id: str, cron_expr: str, *,
                       inputs: dict[str, Any] | None = None,
                       schedule_id: str | None = None,
                       is_active: bool = True) -> ScheduleRecord:
        """注册定时调度（幂等：同名 cron 不会重复创建同一 schedule_id）。"""
        validate_cron(cron_expr)
        record = ScheduleRecord(
            workflow_id=workflow_id,
            cron_expr=cron_expr.strip(),
            is_active=is_active,
            input_json=inputs or {},
            next_run_at=compute_next_run(cron_expr),
        )
        if schedule_id:
            record.schedule_id = schedule_id
        return await self.store.save_schedule(record)

    async def list(self, active_only: bool = False) -> list[ScheduleRecord]:
        """列出调度记录。"""
        return await self.store.list_schedules(active_only=active_only)

    async def get(self, schedule_id: str) -> ScheduleRecord | None:
        """按 ID 查询调度记录。"""
        return await self.store.get_schedule(schedule_id)

    async def activate(self, schedule_id: str) -> ScheduleRecord:
        """激活调度。"""
        record = await self.store.get_schedule(schedule_id)
        if record is None:
            raise ScheduleError(f"调度记录不存在: {schedule_id}")
        record.is_active = True
        record.next_run_at = compute_next_run(record.cron_expr)
        return await self.store.update_schedule(record)

    async def pause(self, schedule_id: str) -> ScheduleRecord:
        """暂停调度。"""
        record = await self.store.get_schedule(schedule_id)
        if record is None:
            raise ScheduleError(f"调度记录不存在: {schedule_id}")
        record.is_active = False
        return await self.store.update_schedule(record)

    async def fire(self, record: ScheduleRecord, *, now: datetime | None = None
                   ) -> dict[str, Any]:
        """立即触发一次调度并推进 next_run_at。

        Returns:
            `{"schedule_id", "workflow_id", "run_id", "triggered_at"}`。
        """
        triggered_at = utc_now_iso()
        run_id = None
        result: dict[str, Any] = {
            "schedule_id": record.schedule_id,
            "workflow_id": record.workflow_id,
            "triggered_at": triggered_at,
        }
        if self.enqueue is not None:
            await self.enqueue(
                {
                    "schedule_id": record.schedule_id,
                    "workflow_id": record.workflow_id,
                    "inputs": record.input_json,
                }
            )
            result["run_id"] = None
            result["status"] = "QUEUED"
        elif self.trigger is not None:
            run = await self.trigger(record.workflow_id, record.input_json)
            run_id = getattr(run, "run_id", None)
            result["run_id"] = run_id
            result["status"] = getattr(getattr(run, "status", None), "value", None)
        record.last_run_at = triggered_at
        record.next_run_at = compute_next_run(record.cron_expr, base=now or datetime.now(UTC))
        await self.store.update_schedule(record)
        result["next_run_at"] = record.next_run_at
        return result

    async def tick(self, *, now: datetime | None = None) -> list[dict[str, Any]]:
        """检查所有活跃调度，触发到期项（一次轮询）。"""
        fired: list[dict[str, Any]] = []
        for record in await self.store.list_schedules(active_only=True):
            if is_due(record, now=now):
                fired.append(await self.fire(record, now=now))
        return fired

    async def start(self) -> None:
        """启动后台轮询任务。"""
        if self._task is not None:
            return
        self._running = True

        async def loop() -> None:
            while self._running:
                try:
                    await self.tick()
                except Exception:  # noqa: BLE001 - 调度循环不因单次失败退出
                    pass
                await asyncio.sleep(self.poll_interval)

        self._task = asyncio.create_task(loop())

    async def stop(self) -> None:
        """停止后台轮询任务。"""
        self._running = False
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
            self._task = None


__all__ = [
    "CronScheduler",
    "ScheduleError",
    "compute_next_run",
    "is_due",
    "validate_cron",
]
