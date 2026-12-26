"""运行实例与步骤运行状态数据模型（Run / StepRun / Checkpoint）。"""

from __future__ import annotations

from enum import Enum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from workflow_engine.models.common import new_run_id, new_step_run_id, new_trace_id, utc_now_iso


class RunStatus(str, Enum):
    """工作流运行实例状态。"""

    PENDING = "PENDING"
    RUNNING = "RUNNING"
    SUSPENDED = "SUSPENDED"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


class StepStatus(str, Enum):
    """步骤运行状态。"""

    PENDING = "PENDING"
    RUNNING = "RUNNING"
    WAITING_APPROVAL = "WAITING_APPROVAL"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    REJECTED = "REJECTED"
    SKIPPED = "SKIPPED"


class StepOutput(BaseModel):
    """步骤执行产物。"""

    model_config = ConfigDict(extra="allow")

    output: dict[str, Any] = Field(default_factory=dict)
    next_step: str | None = Field(default=None, description="显式跳转目标步骤")
    status: StepStatus = Field(default=StepStatus.COMPLETED)


class WorkflowRun(BaseModel):
    """工作流运行实例。"""

    run_id: str = Field(default_factory=new_run_id)
    workflow_id: str
    workflow_name: str | None = None
    status: RunStatus = RunStatus.PENDING
    context: dict[str, Any] = Field(default_factory=dict, description="全局运行上下文")
    current_step: str | None = None
    error: str | None = None
    trace_id: str = Field(default_factory=new_trace_id)
    created_at: str = Field(default_factory=utc_now_iso)
    started_at: str | None = None
    finished_at: str | None = None
    spec_json: dict[str, Any] | None = Field(default=None, description="运行时的 DSL 快照")


class StepRun(BaseModel):
    """单个步骤的一次运行记录（attempt 维度）。"""

    step_run_id: str = Field(default_factory=new_step_run_id)
    run_id: str
    step_id: str
    step_type: str
    status: StepStatus = StepStatus.PENDING
    attempt: int = 0
    input_json: dict[str, Any] = Field(default_factory=dict)
    output_json: dict[str, Any] = Field(default_factory=dict)
    error: str | None = None
    next_step: str | None = None
    started_at: str | None = None
    finished_at: str | None = None


class Checkpoint(BaseModel):
    """步骤级检查点快照（可用于恢复与导出）。"""

    run_id: str
    step_id: str
    status: StepStatus
    attempt: int
    output: dict[str, Any] = Field(default_factory=dict)
    context: dict[str, Any] = Field(default_factory=dict)
    created_at: str = Field(default_factory=utc_now_iso)
