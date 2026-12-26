"""断点恢复管理器：检测未完成运行、回填上下文、跳过已完成步骤并重拾孤儿步骤。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from workflow_engine.models.execution import (
    RunStatus,
    StepRun,
    StepStatus,
    WorkflowRun,
)
from workflow_engine.models.workflow import WorkflowSpec
from workflow_engine.engine.state_machine import is_terminal_step


@dataclass
class RecoveryState:
    """恢复分析结果。

    Attributes:
        run: 运行实例。
        spec: 工作流定义。
        completed_steps: 已处于终态的步骤（严格跳过，绝不重跑）。
        orphan_steps: 崩溃时处于 `RUNNING` 的步骤（需要重拾或幂等命中）。
        next_step: 恢复后应继续执行的步骤 ID（已跳过完成步骤后）。
        skipped_step_ids: 本次恢复跳过的步骤 ID 列表。
        context: 从已完成步骤输出回填的全局上下文。
    """

    run: WorkflowRun
    spec: WorkflowSpec
    completed_steps: dict[str, StepRun] = field(default_factory=dict)
    orphan_steps: list[StepRun] = field(default_factory=list)
    next_step: str | None = None
    skipped_step_ids: list[str] = field(default_factory=list)
    context: dict[str, Any] = field(default_factory=dict)


class RecoveryManager:
    """断点恢复分析器（依赖显式注入的 Store）。

    职责：
        1. 列出所有未完成（RUNNING / SUSPENDED / PENDING）的运行实例；
        2. 从 `step_runs` 回填全局上下文（已完成步骤输出）；
        3. 跳过 `COMPLETED` / `SKIPPED` / `REJECTED` 步骤；
        4. 定位并重新评估 `RUNNING` 孤儿步骤；
        5. 计算恢复后的下一跳。
    """

    def __init__(self, store: Any) -> None:
        self.store = store

    async def detect_incomplete_runs(self) -> list[WorkflowRun]:
        """检测所有处于未完成状态的运行实例。"""
        incomplete: list[WorkflowRun] = []
        for status in (RunStatus.RUNNING, RunStatus.SUSPENDED, RunStatus.PENDING):
            incomplete.extend(await self.store.list_runs(status=status.value))
        return incomplete

    async def analyze(self, run: WorkflowRun, spec: WorkflowSpec) -> RecoveryState:
        """分析一个运行实例的恢复状态。

        Args:
            run: 待恢复的运行实例。
            spec: 工作流定义。

        Returns:
            `RecoveryState`，含已完成步骤、孤儿步骤、回填上下文与下一跳。
        """
        records = await self.store.list_step_runs(run.run_id)
        completed: dict[str, StepRun] = {}
        orphans: list[StepRun] = []

        for record in records:
            if is_terminal_step(record.status):
                completed[record.step_id] = record
            elif record.status == StepStatus.RUNNING:
                orphans.append(record)

        context: dict[str, Any] = dict(run.context or {})
        steps_context: dict[str, Any] = dict(context.get("steps") or {})
        for step_id, record in completed.items():
            steps_context.setdefault(step_id, {
                "output": record.output_json or {},
                "status": record.status.value,
                "next_step": record.next_step,
            })
        context["steps"] = steps_context

        next_step = self._compute_next_step(spec, run, completed)
        skipped = [step_id for step_id in completed]

        return RecoveryState(
            run=run,
            spec=spec,
            completed_steps=completed,
            orphan_steps=orphans,
            next_step=next_step,
            skipped_step_ids=skipped,
            context=context,
        )

    def _compute_next_step(
        self,
        spec: WorkflowSpec,
        run: WorkflowRun,
        completed: dict[str, StepRun],
    ) -> str | None:
        """按跳转链跳过已完成步骤，推断应执行的下一步。"""
        from workflow_engine.parser.yaml_parser import END_STEP, resolve_next_step

        candidate = run.current_step or spec.entry_step_id()
        visited: set[str] = set()
        while candidate and candidate != END_STEP:
            if candidate in visited:
                break
            visited.add(candidate)
            if candidate not in completed:
                return candidate
            record = completed[candidate]
            stored_next = record.next_step
            if not stored_next and candidate in spec.step_map():
                stored_next = resolve_next_step(spec, candidate)
            candidate = stored_next
        return None

    async def decide_orphan_action(
        self,
        orphan: StepRun,
        idempotency_manager: Any | None = None,
        *,
        idempotency_key: str | None = None,
    ) -> str:
        """决定 `RUNNING` 孤儿步骤的处置方式。

        Returns:
            `"reuse_cache"`：幂等键已命中 COMPLETED，可直接复用结果而不重跑；
            `"rerun"`：需要重新执行该步骤。
        """
        if idempotency_manager is None:
            return "rerun"
        key = idempotency_key or orphan.output_json.get("idempotency_key")
        if not key:
            return "rerun"
        record = await idempotency_manager.check(str(key))
        if record is not None and record.status == "COMPLETED":
            return "reuse_cache"
        return "rerun"

    async def recover(self, run_id: str, *, load_spec: Any,
                      executor: Any) -> WorkflowRun:
        """执行一次恢复：分析运行状态并委托执行器继续推进。

        Args:
            run_id: 待恢复的运行实例 ID。
            load_spec: 异步可调用对象，按运行实例返回 `WorkflowSpec`。
            executor: 具备 `execute_run(run, spec, resume=True)` 的执行器。

        Raises:
            NotFoundError: 运行实例不存在。
        """
        from workflow_engine.store.base import NotFoundError

        run = await self.store.get_run(run_id)
        if run is None:
            raise NotFoundError(f"运行实例不存在: {run_id}")
        spec = await load_spec(run)
        state = await self.analyze(run, spec)
        # 回填上下文后交由执行器推进（执行器内部严格跳过终态步骤）
        run.context = state.context
        if state.next_step:
            run.current_step = state.next_step
        snapshot = run.model_copy()
        return await executor.execute_run(snapshot, spec, resume=True)


__all__ = ["RecoveryManager", "RecoveryState"]
