"""工作流执行驱动器：单次 run 的步进调度、状态流转守卫、重试退避与审批挂起。"""

from __future__ import annotations

import asyncio
from typing import Any

from workflow_engine.engine.state_machine import (
    InvalidStateTransitionError,
    assert_run_transition,
    assert_step_transition,
    is_terminal_step,
)
from workflow_engine.models.execution import (
    RunStatus,
    StepOutput,
    StepRun,
    StepStatus,
    WorkflowRun,
)
from workflow_engine.models.workflow import StepSpec, StepType, WorkflowSpec
from workflow_engine.models.common import new_span_id, utc_now_iso
from workflow_engine.parser.yaml_parser import END_STEP, resolve_next_step
from workflow_engine.steps.base import (
    StepContext,
    StepExecutionError,
    get_executor_class,
)
from workflow_engine.trace import TraceWriter, normalize_trace_id


class WorkflowExecutor:
    """工作流执行驱动器（依赖显式注入的 Store / TraceWriter / Settings）。"""

    def __init__(
        self,
        *,
        store: Any,
        trace_writer: TraceWriter,
        settings: Any,
        idempotency_manager: Any | None = None,
        tools: dict[str, Any] | None = None,
        branch_runner: Any | None = None,
    ) -> None:
        self.store = store
        self.trace_writer = trace_writer
        self.settings = settings
        self.idempotency_manager = idempotency_manager
        self.tools = tools or {}
        self.branch_runner = branch_runner

    # ------------------------------------------------------------------ public

    async def execute_run(self, run: WorkflowRun, spec: WorkflowSpec, *,
                          resume: bool = False) -> WorkflowRun:
        """推进一个运行实例直到结束、失败或挂起。

        Args:
            run: 运行实例（状态与上下文会被就地更新并落库）。
            spec: 工作流定义。
            resume: 是否为恢复执行（跳过已完成步骤，不重写 started_at）。

        Returns:
            更新后的 `WorkflowRun`。

        Side effects:
            写 `workflow_runs` / `step_runs` / `approvals` 表与 Trace JSONL。
        """
        step_map = spec.step_map()
        existing_steps = await self.store.list_step_runs(run.run_id)
        completed: dict[str, StepRun] = {}
        for record in existing_steps:
            if is_terminal_step(record.status):
                completed[record.step_id] = record

        if not resume:
            assert_run_transition(run.status, RunStatus.RUNNING)
            run.status = RunStatus.RUNNING
            run.started_at = run.started_at or utc_now_iso()
            run.finished_at = None
            run.error = None
            run.context.setdefault("steps", {})
            run.context.setdefault("inputs", {})
            await self.store.update_run(run)
            self.trace_writer.write_workflow_run(
                run_id=run.run_id, status="started", trace_id=run.trace_id,
                attrs={"workflow_id": run.workflow_id},
            )
        else:
            if run.status == RunStatus.SUSPENDED:
                assert_run_transition(run.status, RunStatus.RUNNING)
                run.status = RunStatus.RUNNING
            elif run.status in {RunStatus.FAILED, RunStatus.PENDING}:
                assert_run_transition(run.status, RunStatus.RUNNING)
                run.status = RunStatus.RUNNING
            elif run.status != RunStatus.RUNNING:
                assert_run_transition(run.status, RunStatus.RUNNING)
            run.error = None
            await self.store.update_run(run)

        current_step = run.current_step or spec.entry_step_id()
        executed_steps = 0
        max_steps = getattr(self.settings, "max_steps_per_run", 1000)

        while current_step:
            executed_steps += 1
            if executed_steps > max_steps:
                await self._fail_run(run, f"超过单次运行最大步进次数 {max_steps}", None)
                return run

            if current_step == END_STEP:
                break

            step = step_map.get(current_step)
            if step is None:
                await self._fail_run(run, f"步骤不存在: {current_step}", None)
                return run

            # 已完成 / 已跳过 / 已拒绝的步骤严格跳过（Durable 恢复核心约束）
            if current_step in completed:
                record = completed[current_step]
                current_step = self._resolve_next(spec, current_step, record.next_step)
                run.current_step = current_step
                continue

            # 该步骤已有终态 FAILED 记录且没有可用重试，则视为阻塞
            pending_failure = next(
                (r for r in existing_steps
                 if r.step_id == current_step and r.status == StepStatus.FAILED),
                None,
            )
            attempt_offset = pending_failure.attempt + 1 if pending_failure else 0

            started_at = utc_now_iso()
            step_run = StepRun(
                run_id=run.run_id,
                step_id=step.id,
                step_type=step.type.value,
                status=StepStatus.PENDING,
                attempt=attempt_offset,
                input_json={},
                started_at=None,
            )
            assert_step_transition(step_run.status, StepStatus.RUNNING)
            step_run.status = StepStatus.RUNNING
            step_run.started_at = started_at
            run.current_step = current_step
            await self.store.checkpoint(run, step_run)

            result = await self._execute_step_with_retry(run, spec, step, step_run,
                                                         attempt_offset)
            if result is None:
                return run  # 挂起或失败已在内部处理

            output, next_step = result

            # 审批步骤的挂起由 _execute_step_with_retry 内部处理，这里仅处理常规完成
            run.context.setdefault("steps", {})[step.id] = {
                "output": output,
                "status": step_run.status.value,
            }
            step_run.output_json = output
            step_run.status = StepStatus.COMPLETED
            step_run.finished_at = utc_now_iso()
            step_run.next_step = next_step
            completed[step.id] = step_run
            current_step = next_step
            run.current_step = current_step
            await self.store.checkpoint(run, step_run)

        # 正常结束
        assert_run_transition(run.status, RunStatus.COMPLETED)
        run.status = RunStatus.COMPLETED
        run.current_step = None
        run.finished_at = utc_now_iso()
        await self.store.update_run(run)
        self.trace_writer.write_workflow_run(
            run_id=run.run_id, status="completed", trace_id=run.trace_id,
            attrs={"workflow_id": run.workflow_id},
        )
        return run

    # ------------------------------------------------------------- step retry

    async def _execute_step_with_retry(
        self,
        run: WorkflowRun,
        spec: WorkflowSpec,
        step: StepSpec,
        step_run: StepRun,
        attempt_offset: int,
    ) -> tuple[dict[str, Any], str | None] | None:
        """执行步骤并按 `RetryPolicy` 重试。

        Returns:
            `(output, next_step)` 成功；`None` 表示已挂起（审批）或已失败。
        """
        policy = step.retry
        max_attempts = policy.max_retries + 1
        last_error: str | None = None

        for attempt in range(attempt_offset, attempt_offset + max_attempts):
            step_run.attempt = attempt
            step_run.status = StepStatus.RUNNING
            step_run.started_at = step_run.started_at or utc_now_iso()
            step_run.error = None

            context = await self._build_context(run, spec, step, attempt)
            executor_cls = get_executor_class(step.type)
            if step.type == StepType.TOOL:
                executor = executor_cls(tools=self.tools or None)
            elif step.type == StepType.PARALLEL and self.branch_runner is not None:
                executor = executor_cls(branch_runner=self.branch_runner)
            else:
                executor = executor_cls()

            try:
                output: StepOutput
                if step.timeout_seconds:
                    output = await asyncio.wait_for(
                        executor.execute(context), timeout=step.timeout_seconds
                    )
                else:
                    output = await executor.execute(context)
            except TimeoutError:
                last_error = f"步骤 {step.id} 超时（{step.timeout_seconds}s）"
                error_retryable = True
            except StepExecutionError as exc:
                last_error = str(exc)
                error_retryable = exc.retryable
            except InvalidStateTransitionError:
                raise
            except Exception as exc:  # noqa: BLE001 - 引擎兜底记录并转 FAILED
                last_error = f"{type(exc).__name__}: {exc}"
                error_retryable = True
            else:
                # 审批步骤：挂起运行，等待外部决策
                if output.status == StepStatus.WAITING_APPROVAL:
                    return await self._suspend_for_approval(run, step, step_run, output)
                next_step = output.next_step
                if next_step is None:
                    next_step = resolve_next_step(spec, step.id)
                if next_step == END_STEP:
                    next_step = None
                return output.output, next_step

            # --- 失败分支 ---
            step_run.error = last_error
            is_last = attempt == attempt_offset + max_attempts - 1
            if not error_retryable or is_last:
                step_run.status = StepStatus.FAILED
                step_run.finished_at = utc_now_iso()
                await self._fail_run(run, last_error or "步骤执行失败", step_run)
                return None

            # 可重试且未超限：等待退避后进入下一次 attempt
            delay = policy.delay_for(attempt - attempt_offset + 1)
            default_backoff = getattr(self.settings, "default_retry_backoff_seconds", 0.0)
            if delay == 0.0:
                delay = default_backoff
            step_run.status = StepStatus.FAILED
            await self.store.checkpoint(run, step_run)
            if delay > 0:
                await asyncio.sleep(delay)
            # 重置状态以便下一次 attempt 重新进入 RUNNING
            step_run.status = StepStatus.PENDING

        return None

    # --------------------------------------------------------------- approval

    async def _suspend_for_approval(
        self,
        run: WorkflowRun,
        step: StepSpec,
        step_run: StepRun,
        output: StepOutput,
    ) -> None:
        """持久化审批请求并把运行置为 SUSPENDED。"""
        from workflow_engine.models.approval import ApprovalRequest

        request = ApprovalRequest(
            run_id=run.run_id,
            step_id=step.id,
            title=output.output.get("title"),
            prompt=output.output.get("prompt"),
            payload=output.output.get("payload") or {},
        )
        payload = dict(request.payload or {})
        payload.setdefault("approval_id", request.approval_id)
        request.payload = payload

        step_run.status = StepStatus.WAITING_APPROVAL
        step_run.output_json = dict(output.output)
        step_run.started_at = step_run.started_at or utc_now_iso()
        assert_run_transition(run.status, RunStatus.SUSPENDED)
        run.status = RunStatus.SUSPENDED
        run.current_step = step.id
        await self.store.create_approval(request)
        await self.store.checkpoint(run, step_run)
        self.trace_writer.write_workflow_run(
            run_id=run.run_id, status="suspended", trace_id=run.trace_id,
            attrs={"workflow_id": run.workflow_id, "step_id": step.id,
                   "approval_id": request.approval_id},
        )
        return None

    # --------------------------------------------------------------- failures

    async def _fail_run(self, run: WorkflowRun, error: str,
                        step_run: StepRun | None) -> None:
        """将运行标记为 FAILED 并持久化错误。"""
        if step_run is not None:
            step_run.status = StepStatus.FAILED
            step_run.error = error
            step_run.finished_at = utc_now_iso()
        assert_run_transition(run.status, RunStatus.FAILED)
        run.status = RunStatus.FAILED
        run.error = error
        run.finished_at = utc_now_iso()
        await self.store.checkpoint(run, step_run)
        self.trace_writer.write_workflow_run(
            run_id=run.run_id, status="failed", trace_id=run.trace_id, error=error,
            attrs={"workflow_id": run.workflow_id},
        )

    # ---------------------------------------------------------------- helpers

    async def _build_context(self, run: WorkflowRun, spec: WorkflowSpec,
                             step: StepSpec, attempt: int) -> StepContext:
        """构造步骤执行上下文（渲染输入模板与变量表）。"""
        from workflow_engine.parser.template import render_mapping

        variables = {
            "steps": run.context.get("steps", {}),
            "inputs": run.context.get("inputs", {}),
            "run": {"run_id": run.run_id, "workflow_id": run.workflow_id},
        }
        rendered_input = render_mapping(step.input or {}, variables) if step.input else {}
        rendered_params = render_mapping(step.params or {}, variables) if step.params else {}
        spec_for_step = step.model_copy(update={"params": rendered_params})
        return StepContext(
            run_id=run.run_id,
            step_id=step.id,
            spec=spec_for_step,
            input_data=rendered_input,
            variables=variables,
            attempt=attempt,
            trace_id=normalize_trace_id(run.trace_id),
            span_id=new_span_id(),
            parent_id=None,
            settings=self.settings,
            trace_writer=self.trace_writer,
            idempotency_manager=self.idempotency_manager,
            branch_runner=self.branch_runner,
        )

    def _resolve_next(self, spec: WorkflowSpec, step_id: str,
                      stored_next: str | None) -> str | None:
        """基于已落库的 next_step 或工作流定义解析下一跳。"""
        if stored_next:
            return None if stored_next == END_STEP else stored_next
        next_step = resolve_next_step(spec, step_id)
        return None if next_step == END_STEP else next_step


__all__ = ["WorkflowExecutor"]
