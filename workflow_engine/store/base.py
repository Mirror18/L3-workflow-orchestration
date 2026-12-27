"""存储层公共接口定义：`WorkflowStore` 抽象协议与异常类型。"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

from workflow_engine.models.approval import ApprovalRequest
from workflow_engine.models.execution import StepRun, WorkflowRun
from workflow_engine.models.idempotency import IdempotencyRecord
from workflow_engine.models.schedule import ScheduleRecord
from workflow_engine.models.workflow import WorkflowRecord


class StoreError(RuntimeError):
    """存储层通用异常。"""


class NotFoundError(StoreError):
    """请求的记录不存在。"""


class ConflictError(StoreError):
    """状态更新冲突（并发写入或非法覆盖）。"""


class WorkflowStore(ABC):
    """持久化存储抽象接口（当前唯一实现：PostgreSQL / asyncpg）。"""

    @abstractmethod
    async def initialize(self) -> None:
        """初始化连接池/表结构（幂等，可重复调用）。"""

    @abstractmethod
    async def close(self) -> None:
        """释放连接资源。"""

    # ---------- workflows ----------

    @abstractmethod
    async def save_workflow(self, record: WorkflowRecord) -> WorkflowRecord:
        """保存（或覆盖更新）工作流定义记录。"""

    @abstractmethod
    async def get_workflow(self, workflow_id: str) -> WorkflowRecord | None:
        """按 ID 查询工作流定义。"""

    @abstractmethod
    async def list_workflows(self) -> list[WorkflowRecord]:
        """列出所有工作流定义。"""

    # ---------- workflow_runs ----------

    @abstractmethod
    async def create_run(self, run: WorkflowRun) -> WorkflowRun:
        """创建运行实例记录。"""

    @abstractmethod
    async def get_run(self, run_id: str) -> WorkflowRun | None:
        """按 run_id 查询运行实例。"""

    @abstractmethod
    async def list_runs(self, status: str | None = None,
                        workflow_id: str | None = None) -> list[WorkflowRun]:
        """列出运行实例（可按状态/工作流过滤）。"""

    @abstractmethod
    async def update_run(self, run: WorkflowRun) -> WorkflowRun:
        """更新运行实例状态与上下文（原子写入）。"""

    @abstractmethod
    async def update_run_status(self, run_id: str, status: str, *,
                                error: str | None = None,
                                context: dict[str, Any] | None = None,
                                current_step: str | None = None,
                                finished_at: str | None = None,
                                started_at: str | None = None) -> None:
        """原子更新运行状态（并发安全）。"""

    # ---------- step_runs ----------

    @abstractmethod
    async def save_step_run(self, step_run: StepRun) -> StepRun:
        """插入或更新一条步骤运行记录。"""

    @abstractmethod
    async def get_step_run(self, step_run_id: str) -> StepRun | None:
        """按 step_run_id 查询步骤运行记录。"""

    @abstractmethod
    async def list_step_runs(self, run_id: str) -> list[StepRun]:
        """列出某运行的全部步骤记录（按开始时间/插入顺序）。"""

    @abstractmethod
    async def latest_step_run(self, run_id: str, step_id: str) -> StepRun | None:
        """返回某步骤最近一次 attempt 的记录。"""

    @abstractmethod
    async def checkpoint(self, run: WorkflowRun, step_run: StepRun | None = None) -> None:
        """原子级 Checkpoint：在同一事务内写入步骤结果并更新运行上下文。

        参数:
            run: 最新运行实例（含更新后的 context / status / current_step）。
            step_run: 可选的步骤运行记录，同时落库。
        """

    # ---------- approvals ----------

    @abstractmethod
    async def create_approval(self, request: ApprovalRequest) -> ApprovalRequest:
        """创建审批请求。"""

    @abstractmethod
    async def get_approval(self, approval_id: str) -> ApprovalRequest | None:
        """按 approval_id 查询审批请求。"""

    @abstractmethod
    async def get_pending_approval(self, run_id: str, step_id: str) -> ApprovalRequest | None:
        """查询某运行某步骤当前的待决审批（decision 为空）。"""

    @abstractmethod
    async def resolve_approval(self, approval_id: str, decision: str,
                               comment: str | None = None,
                               approver: str | None = None) -> ApprovalRequest:
        """提交审批决策并返回更新后的审批记录。"""

    @abstractmethod
    async def list_approvals(self, run_id: str) -> list[ApprovalRequest]:
        """列出某运行的全部审批记录。"""

    # ---------- idempotency ----------

    @abstractmethod
    async def get_idempotency(self, key: str) -> IdempotencyRecord | None:
        """查询幂等键记录。"""

    @abstractmethod
    async def acquire_idempotency(self, record: IdempotencyRecord) -> IdempotencyRecord | None:
        """原子获取幂等键（PENDING 锁）。

        Returns:
            获取成功返回 None；若键已存在且为 COMPLETED，返回已存在记录（调用方直接复用结果）。
            若键处于 PENDING 且未过期，抛出 `ConflictError`。
        """

    @abstractmethod
    async def commit_idempotency(self, key: str, output: dict[str, Any]) -> None:
        """将幂等键标记为 COMPLETED 并缓存输出。"""

    @abstractmethod
    async def fail_idempotency(self, key: str, error: str) -> None:
        """将幂等键标记为 FAILED 并记录错误（允许后续重试）。"""

    # ---------- schedules ----------

    @abstractmethod
    async def save_schedule(self, record: ScheduleRecord) -> ScheduleRecord:
        """创建或更新定时调度记录。"""

    @abstractmethod
    async def get_schedule(self, schedule_id: str) -> ScheduleRecord | None:
        """按 ID 查询定时调度。"""

    @abstractmethod
    async def list_schedules(self, active_only: bool = False) -> list[ScheduleRecord]:
        """列出定时调度记录。"""

    @abstractmethod
    async def update_schedule(self, record: ScheduleRecord) -> ScheduleRecord:
        """更新定时调度状态（激活/暂停/触发时间）。"""
