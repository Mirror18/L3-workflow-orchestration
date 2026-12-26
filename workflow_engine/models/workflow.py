"""工作流定义（DSL）数据模型：步骤、重试策略、分支与工作流规格。"""

from __future__ import annotations

from enum import Enum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator


class StepType(str, Enum):
    """步骤类型枚举。"""

    LLM = "llm"
    AGENT = "agent"
    TOOL = "tool"
    APPROVAL = "approval"
    CONDITION = "condition"
    PARALLEL = "parallel"


class RetryPolicy(BaseModel):
    """步骤级重试策略。"""

    model_config = ConfigDict(extra="forbid")

    max_retries: int = Field(default=0, ge=0, description="失败后最多重试次数")
    backoff: str = Field(default="fixed", description="退避方式：fixed | exponential")
    backoff_seconds: float = Field(default=1.0, ge=0.0, description="初始退避秒数")
    max_backoff_seconds: float = Field(default=30.0, ge=0.0, description="退避上限秒数")

    @field_validator("backoff")
    @classmethod
    def _check_backoff(cls, value: str) -> str:
        if value not in {"fixed", "exponential"}:
            raise ValueError("backoff 只能是 fixed 或 exponential")
        return value

    def delay_for(self, attempt: int) -> float:
        """计算第 `attempt` 次重试（从 1 开始）前的等待秒数。"""
        if attempt <= 0:
            return 0.0
        if self.backoff == "exponential":
            raw = self.backoff_seconds * (2 ** (attempt - 1))
        else:
            raw = self.backoff_seconds
        return min(raw, self.max_backoff_seconds)


class BranchSpec(BaseModel):
    """并行步骤中的单个分支定义（分支内步骤按序执行）。"""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(description="分支唯一标识")
    steps: list[StepSpec] = Field(default_factory=list, description="分支内的步骤序列")

    @field_validator("steps")
    @classmethod
    def _check_steps(cls, value: list[StepSpec]) -> list[StepSpec]:
        if not value:
            raise ValueError("分支至少包含一个步骤")
        return value


class StepSpec(BaseModel):
    """单个步骤的定义。"""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(description="步骤唯一标识（工作流内唯一）")
    type: StepType = Field(description="步骤类型")
    name: str | None = Field(default=None, description="可读名称")
    description: str | None = Field(default=None, description="步骤说明")
    params: dict[str, Any] = Field(default_factory=dict, description="步骤类型专属参数")
    input: dict[str, Any] = Field(default_factory=dict, description="输入映射（支持模板变量）")
    next: str | None = Field(default=None, description="显式下一跳步骤 ID")
    reject_target: str | None = Field(default=None, description="审批被 reject 时的跳转目标")
    expression: str | None = Field(default=None, description="condition 步骤的条件表达式")
    branches: list[BranchSpec] = Field(default_factory=list, description="parallel 步骤的分支")
    retry: RetryPolicy = Field(default_factory=RetryPolicy, description="重试策略")
    timeout_seconds: float | None = Field(default=None, gt=0, description="步骤超时秒数")
    idempotency_key: str | None = Field(default=None, description="自定义幂等键模板")

    @field_validator("id")
    @classmethod
    def _check_id(cls, value: str) -> str:
        if not value or not value.strip():
            raise ValueError("步骤 id 不能为空")
        return value

    @field_validator("branches")
    @classmethod
    def _check_branches(cls, value: list[BranchSpec], info: Any) -> list[BranchSpec]:
        if value:
            seen: set[str] = set()
            for branch in value:
                if branch.id in seen:
                    raise ValueError(f"分支 id 重复: {branch.id}")
                seen.add(branch.id)
        return value


StepSpec.model_rebuild()
BranchSpec.model_rebuild()


class WorkflowSpec(BaseModel):
    """工作流定义整体规格。"""

    model_config = ConfigDict(extra="forbid")

    id: str | None = Field(default=None, description="工作流 ID（缺省时由服务生成）")
    name: str = Field(description="工作流名称")
    version: str = Field(default="1", description="版本号")
    description: str | None = Field(default=None)
    start_step: str | None = Field(default=None, description="起始步骤 ID（缺省取第一个步骤）")
    steps: list[StepSpec] = Field(default_factory=list, description="步骤列表")
    metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("steps")
    @classmethod
    def _check_steps(cls, value: list[StepSpec]) -> list[StepSpec]:
        if not value:
            raise ValueError("工作流至少包含一个步骤")
        seen: set[str] = set()
        for step in value:
            if step.id in seen:
                raise ValueError(f"步骤 id 重复: {step.id}")
            seen.add(step.id)
        return value

    def step_map(self) -> dict[str, StepSpec]:
        """返回 `step_id -> StepSpec` 索引映射。"""
        return {step.id: step for step in self.steps}

    def entry_step_id(self) -> str:
        """返回工作流起始步骤 ID。"""
        if self.start_step:
            return self.start_step
        return self.steps[0].id


class WorkflowRecord(BaseModel):
    """持久化层中的工作流记录（含元数据）。"""

    id: str
    name: str
    version: str = "1"
    spec_json: dict[str, Any]
    created_at: str
    updated_at: str
