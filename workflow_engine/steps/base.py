"""步骤执行器基础协议：`StepContext`、`StepExecutor` 与执行器注册表。

约束：本模块及所有具体步骤实现 **不得 import `workflow_engine.engine`**，
仅依赖 `models/`、`config.py`、`trace.py`、`idempotency/` 与 HTTP 客户端。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

import httpx

from workflow_engine.config import Settings
from workflow_engine.models.execution import StepOutput
from workflow_engine.models.workflow import StepSpec, StepType
from workflow_engine.trace import TraceWriter


@dataclass
class StepContext:
    """步骤执行上下文（由引擎构造并注入执行器）。

    Attributes:
        run_id: 所属运行实例 ID。
        step_id: 步骤 ID。
        spec: 步骤定义。
        input_data: 已渲染模板变量的步骤输入。
        variables: 变量表（`steps` / `inputs` 等），供条件与模板求值。
        attempt: 当前重试序号（从 0 开始）。
        trace_id: 调用链追踪 ID。
        span_id: 本步骤 span ID。
        parent_id: 父 span ID。
        settings: 运行配置。
        trace_writer: Trace 写入器。
        http_client: 共享 HTTP 客户端（缺省时步骤内部自建临时客户端）。
        idempotency_manager: 幂等管理器（tool 步骤使用）。
        branch_runner: 并行分支执行回调（由引擎注入，避免 steps 依赖 engine）。
    """

    run_id: str
    step_id: str
    spec: StepSpec
    input_data: dict[str, Any] = field(default_factory=dict)
    variables: dict[str, Any] = field(default_factory=dict)
    attempt: int = 0
    trace_id: str = ""
    span_id: str = ""
    parent_id: str | None = None
    settings: Settings | None = None
    trace_writer: TraceWriter | None = None
    http_client: httpx.AsyncClient | None = None
    idempotency_manager: Any | None = None
    branch_runner: Any | None = None

    def variables_for_expression(self) -> dict[str, Any]:
        """返回用于表达式/模板求值的变量表（含 inputs 别名）。"""
        variables = dict(self.variables)
        variables.setdefault("inputs", self.input_data)
        variables.setdefault("params", self.spec.params)
        return variables

    async def client(self) -> httpx.AsyncClient:
        """返回可用 HTTP 客户端（优先使用注入的共享客户端）。"""
        if self.http_client is not None:
            return self.http_client
        timeout = self.settings.request_timeout_seconds if self.settings else 60.0
        self.http_client = httpx.AsyncClient(timeout=timeout)
        return self.http_client


@runtime_checkable
class StepExecutor(Protocol):
    """步骤执行器异步协议。"""

    async def execute(self, context: StepContext) -> StepOutput:
        """执行步骤并返回 `StepOutput`。"""
        ...


class StepExecutionError(RuntimeError):
    """步骤执行失败（默认按可重试处理）。"""

    def __init__(self, message: str, *, retryable: bool = True) -> None:
        super().__init__(message)
        self.retryable = retryable


class NonRetryableStepError(StepExecutionError):
    """不可重试的步骤错误（配置缺失、参数非法等）。"""

    def __init__(self, message: str) -> None:
        super().__init__(message, retryable=False)


_REGISTRY: dict[StepType, Any] = {}


def register_executor(step_type: StepType, executor_cls: Any) -> None:
    """注册步骤类型对应的执行器类。"""
    _REGISTRY[step_type] = executor_cls


def get_executor_class(step_type: StepType) -> Any:
    """按步骤类型获取执行器类。

    Raises:
        KeyError: 未注册的步骤类型。
    """
    if step_type not in _REGISTRY:
        raise KeyError(f"未注册的步骤类型: {step_type.value}")
    return _REGISTRY[step_type]


def registered_types() -> list[StepType]:
    """返回已注册的步骤类型列表。"""
    return list(_REGISTRY)
