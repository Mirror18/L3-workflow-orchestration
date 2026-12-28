"""L3 请求体 Pydantic v2 模型（严格入参校验，禁止裸 request.json()）。"""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class StrictModel(BaseModel):
    """L3 DSL 允许扩展字段，避免阻断已有工作流定义。"""
    model_config = ConfigDict(extra="allow")


class StartRunRequest(StrictModel):
    inputs: dict[str, Any] = Field(default_factory=dict)
    trace_id: str | None = Field(default=None, max_length=128)
    parent_span_id: str | None = Field(default=None, max_length=128)


class ApprovalRequest(StrictModel):
    decision: Literal["approve", "reject"]
    comment: str | None = Field(default=None, max_length=2000)
    approver: str | None = Field(default=None, max_length=128)


class CreateScheduleRequest(StrictModel):
    workflow_id: str = Field(min_length=1, max_length=128)
    cron_expr: str = Field(min_length=1, max_length=128)
    inputs: dict[str, Any] = Field(default_factory=dict)
    schedule_id: str | None = Field(default=None, max_length=128)
    is_active: bool = True


class CreateWorkflowRequest(BaseModel):
    """支持完整 DSL JSON 或 `{"yaml": "..."}` 文本，允许 DSL 扩展字段。"""
    model_config = ConfigDict(extra="allow")

    yaml_text: str | None = Field(default=None, alias="yaml", max_length=1_000_000)
    id: str | None = Field(default=None, max_length=128)
    spec: dict[str, Any] | None = None

    @field_validator("yaml_text", "id", check_fields=False)
    @classmethod
    def _strip(cls, v: str | None) -> str | None:
        return v.strip() if isinstance(v, str) else v
