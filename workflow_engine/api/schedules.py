"""定时调度 API：POST /v1/schedules、GET /v1/schedules、激活/暂停。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request
from pydantic import ValidationError

from workflow_engine.api.errors import bad_request, not_found
from workflow_engine.api.schemas import CreateScheduleRequest
from workflow_engine.scheduler.cron import ScheduleError

router = APIRouter(prefix="/v1/schedules", tags=["schedules"])


def _scheduler(request: Request) -> Any:
    return request.app.state.scheduler


@router.post("")
async def create_schedule(request: Request) -> Any:
    """注册定时调度：`{"workflow_id","cron_expr","inputs"}`。"""
    try:
        payload = CreateScheduleRequest.model_validate(await request.json())
    except Exception as exc:  # noqa: BLE001
        return bad_request("请求参数校验失败: " + (exc.errors()[0]["msg"] if hasattr(exc, "errors") else "请求体必须是 JSON 对象"))

    workflow_id = payload.workflow_id
    cron_expr = payload.cron_expr

    service = request.app.state.service
    if await service.get_workflow(workflow_id) is None:
        return not_found(f"工作流不存在: {workflow_id}")

    try:
        record = await _scheduler(request).register(
            workflow_id, cron_expr, inputs=payload.inputs,
            schedule_id=payload.schedule_id,
            is_active=payload.is_active,
        )
    except ScheduleError as exc:
        return bad_request(str(exc))
    return record.model_dump(mode="json")


@router.get("")
async def list_schedules(request: Request, active_only: bool = False) -> Any:
    """列出定时调度记录。"""
    records = await _scheduler(request).list(active_only=active_only)
    return {"schedules": [r.model_dump(mode="json") for r in records]}


@router.get("/{schedule_id}")
async def get_schedule(schedule_id: str, request: Request) -> Any:
    """查询单个调度记录。"""
    record = await _scheduler(request).get(schedule_id)
    if record is None:
        return not_found(f"调度记录不存在: {schedule_id}")
    return record.model_dump(mode="json")


@router.post("/{schedule_id}/activate")
async def activate_schedule(schedule_id: str, request: Request) -> Any:
    """激活调度。"""
    try:
        record = await _scheduler(request).activate(schedule_id)
    except ScheduleError as exc:
        return not_found(str(exc))
    return record.model_dump(mode="json")


@router.post("/{schedule_id}/pause")
async def pause_schedule(schedule_id: str, request: Request) -> Any:
    """暂停调度。"""
    try:
        record = await _scheduler(request).pause(schedule_id)
    except ScheduleError as exc:
        return not_found(str(exc))
    return record.model_dump(mode="json")


@router.post("/{schedule_id}/fire")
async def fire_schedule(schedule_id: str, request: Request) -> Any:
    """立即手动触发一次调度（用于验证与运维）。"""
    scheduler = _scheduler(request)
    record = await scheduler.get(schedule_id)
    if record is None:
        return not_found(f"调度记录不存在: {schedule_id}")
    return await scheduler.fire(record)
