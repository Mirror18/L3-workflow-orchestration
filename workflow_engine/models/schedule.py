"""Cron 定时调度数据模型。"""

from __future__ import annotations

from pydantic import BaseModel, Field

from workflow_engine.models.common import new_schedule_id, utc_now_iso


class ScheduleRecord(BaseModel):
    """定时调度记录。"""

    schedule_id: str = Field(default_factory=new_schedule_id)
    workflow_id: str
    cron_expr: str
    is_active: bool = True
    input_json: dict = Field(default_factory=dict)
    last_run_at: str | None = None
    next_run_at: str | None = None
    created_at: str = Field(default_factory=utc_now_iso)
