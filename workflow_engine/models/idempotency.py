"""幂等记录数据模型。"""

from __future__ import annotations

from enum import Enum
from typing import Any

from pydantic import BaseModel, Field

from workflow_engine.models.common import utc_now_iso


class IdempotencyStatus(str, Enum):
    """幂等键生命周期状态。"""

    PENDING = "PENDING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"


class IdempotencyRecord(BaseModel):
    """幂等键记录：缓存副作用结果，防止重复执行。"""

    idempotency_key: str
    run_id: str | None = None
    step_id: str | None = None
    status: IdempotencyStatus = IdempotencyStatus.PENDING
    output_json: dict[str, Any] = Field(default_factory=dict)
    error: str | None = None
    created_at: str = Field(default_factory=utc_now_iso)
    expires_at: str | None = None
