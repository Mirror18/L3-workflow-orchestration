"""人工审批（HITL）交互数据模型。"""

from __future__ import annotations

from enum import Enum
from typing import Any

from pydantic import BaseModel, Field

from workflow_engine.models.common import new_approval_id, utc_now_iso


class ApprovalDecision(str, Enum):
    """审批决策枚举。"""

    APPROVE = "approve"
    REJECT = "reject"


class ApprovalRequest(BaseModel):
    """审批请求：由引擎在进入 approval 步骤时创建。"""

    approval_id: str = Field(default_factory=new_approval_id)
    run_id: str
    step_id: str
    title: str | None = None
    prompt: str | None = None
    payload: dict[str, Any] = Field(default_factory=dict)
    decision: ApprovalDecision | None = None
    comment: str | None = None
    approver: str | None = None
    created_at: str = Field(default_factory=utc_now_iso)
    resolved_at: str | None = None

    @property
    def resolved(self) -> bool:
        """是否已有审批决策。"""
        return self.decision is not None
