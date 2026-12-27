"""工作流服务门面：聚合 Store / TraceWriter / WorkflowExecutor，对外提供顶层 API。"""

from __future__ import annotations

import time
from typing import Any

from workflow_engine.config import Settings, load_settings
from workflow_engine.engine.executor import WorkflowExecutor
from workflow_engine.engine.state_machine import (
    InvalidStateTransitionError,
    assert_run_transition,
    assert_step_transition,
)
from workflow_engine.idempotency.manager import IdempotencyManager
from workflow_engine.models.approval import ApprovalDecision, ApprovalRequest
from workflow_engine.models.common import new_id, new_span_id, utc_now_iso
from workflow_engine.models.execution import (
    RunStatus,
    StepRun,
    StepStatus,
    WorkflowRun,
)
from workflow_engine.models.workflow import WorkflowRecord, WorkflowSpec
from workflow_engine.parser.yaml_parser import (
    END_STEP,
    WorkflowParseError,
    parse_workflow_dict,
    parse_workflow_text,
    resolve_next_step,
)
from workflow_engine.store import create_store
from workflow_engine.store.base import ConflictError, NotFoundError, WorkflowStore
from workflow_engine.trace import TraceWriter, normalize_trace_id


class WorkflowService:
    """工作流服务门面（单点协调，所有状态变更经由此处）。"""

    def __init__(self, settings: Settings | None = None, *,
                 store: WorkflowStore | None = None,
                 trace_writer: TraceWriter | None = None,
                 tools: dict[str, Any] | None = None,
                 messaging: Any | None = None) -> None:
        self.settings = settings or load_settings()
        self.store = store or create_store(
            self.settings.database_url, schema=self.settings.db_schema
        )
        self.trace = trace_writer or TraceWriter(self.settings.trace_dir)
        self.tools = tools or {}
        self.messaging = messaging
        self.idempotency = IdempotencyManager(self.store)
        self.executor = WorkflowExecutor(
            store=self.store,
            trace_writer=self.trace,
            settings=self.settings,
            idempotency_manager=self.idempotency,
            tools=self.tools,
        )
        self._initialized = False

    # --------------------------------------------------------------- lifecycle

    async def initialize(self) -> None:
        """初始化存储（建表）。"""
        if not self._initialized:
            await self.store.initialize()
            self._initialized = True

    async def close(self) -> None:
        """释放存储连接。"""
        await self.store.close()
        self._initialized = False

    async def health(self) -> dict[str, Any]:
        """健康检查：返回服务状态与存储类型。"""
        return {
            "status": "ok",
            "layer": "L3",
            "database": "postgresql",
            "db_schema": self.settings.db_schema,
            "trace_dir": self.settings.trace_dir,
        }

    # ---------------------------------------------------------------- workflows

    async def register_workflow(self, spec: WorkflowSpec) -> WorkflowRecord:
        """注册（或更新）工作流定义。"""
        await self.initialize()
        workflow_id = spec.id or f"wf_{new_id('w')[-8:]}"
        spec_with_id = spec.model_copy(update={"id": workflow_id})
        now = utc_now_iso()
        record = WorkflowRecord(
            id=workflow_id,
            name=spec_with_id.name,
            version=spec_with_id.version,
            spec_json=spec_with_id.model_dump(mode="json"),
            created_at=now,
            updated_at=now,
        )
        await self.store.save_workflow(record)
        return record

    async def register_workflow_text(self, text: str, *,
                                     workflow_id: str | None = None) -> WorkflowRecord:
        """从 YAML/JSON 文本注册工作流。"""
        spec = parse_workflow_text(text)
        if workflow_id:
            spec = spec.model_copy(update={"id": workflow_id})
        return await self.register_workflow(spec)

    async def get_workflow(self, workflow_id: str) -> WorkflowRecord | None:
        """查询工作流定义记录。"""
        await self.initialize()
        return await self.store.get_workflow(workflow_id)

    async def list_workflows(self) -> list[WorkflowRecord]:
        """列出全部工作流定义。"""
        await self.initialize()
        return await self.store.list_workflows()

    async def _load_spec(self, workflow_id: str) -> WorkflowSpec:
        record = await self.store.get_workflow(workflow_id)
        if record is None:
            raise NotFoundError(f"工作流不存在: {workflow_id}")
        return parse_workflow_dict(record.spec_json)

    # --------------------------------------------------------------------- runs

    async def start_run(self, workflow_id: str,
                        inputs: dict[str, Any] | None = None,
                        *, trace_id: str | None = None,
                        parent_span_id: str | None = None) -> WorkflowRun:
        """启动一次工作流运行并同步推进到底（完成/失败/挂起）。"""
        await self.initialize()
        spec = await self._load_spec(workflow_id)
        run = WorkflowRun(
            workflow_id=workflow_id,
            workflow_name=spec.name,
            status=RunStatus.PENDING,
            context={
                "inputs": inputs or {},
                "steps": {},
                "_trace_span_id": new_span_id(),
                "_trace_parent_id": parent_span_id,
            },
            trace_id=normalize_trace_id(trace_id),
            spec_json=spec.model_dump(mode="json"),
        )
        await self.store.create_run(run)
        await self._publish_event(
            "l3.workflow.started",
            {"run_id": run.run_id, "workflow_id": run.workflow_id, "trace_id": run.trace_id},
        )
        finished = await self.executor.execute_run(run, spec)
        await self._publish_event(
            f"l3.workflow.{finished.status.value.lower()}",
            {
                "run_id": finished.run_id,
                "workflow_id": finished.workflow_id,
                "status": finished.status.value,
                "trace_id": finished.trace_id,
            },
        )
        return finished

    async def _publish_event(self, routing_key: str, payload: dict[str, Any]) -> None:
        if self.messaging is None:
            return
        try:
            await self.messaging.publish_event(routing_key, payload)
        except Exception:  # noqa: BLE001 - 事件发布失败不阻塞主流程
            import logging

            logging.getLogger(__name__).exception("发布 MQ 事件失败: %s", routing_key)

    async def get_run(self, run_id: str) -> WorkflowRun | None:
        """查询运行实例。"""
        await self.initialize()
        return await self.store.get_run(run_id)

    async def list_runs(self, status: str | None = None,
                        workflow_id: str | None = None) -> list[WorkflowRun]:
        """列出运行实例。"""
        await self.initialize()
        return await self.store.list_runs(status=status, workflow_id=workflow_id)

    async def list_step_runs(self, run_id: str) -> list[StepRun]:
        """列出某运行的全部步骤运行记录。"""
        await self.initialize()
        return await self.store.list_step_runs(run_id)

    async def list_approvals(self, run_id: str) -> list[ApprovalRequest]:
        """列出某运行的全部审批记录。"""
        await self.initialize()
        return await self.store.list_approvals(run_id)

    async def run_detail(self, run_id: str) -> dict[str, Any]:
        """聚合运行详情（含步骤明细、待决审批、导出视图）。"""
        run = await self.get_run(run_id)
        if run is None:
            raise NotFoundError(f"运行实例不存在: {run_id}")
        steps = await self.store.list_step_runs(run_id)
        approvals = await self.store.list_approvals(run_id)
        pending = [a for a in approvals if not a.resolved]
        return {
            "run": run.model_dump(mode="json"),
            "steps": [s.model_dump(mode="json") for s in steps],
            "approvals": [a.model_dump(mode="json") for a in approvals],
            "pending_approvals": [a.model_dump(mode="json") for a in pending],
        }

    # ---------------------------------------------------------------- approval

    async def submit_approval(
        self,
        run_id: str,
        step_id: str,
        decision: str | ApprovalDecision,
        *,
        comment: str | None = None,
        approver: str | None = None,
    ) -> WorkflowRun:
        """提交人工审批决策并唤醒工作流继续执行。

        approve: 该步骤置 COMPLETED，继续 `step.next`（或顺序下一跳）；
        reject: 该步骤置 REJECTED，跳到 `reject_target`，无拒绝分支则运行 FAILED。
        """
        await self.initialize()
        try:
            decision_enum = (decision if isinstance(decision, ApprovalDecision)
                             else ApprovalDecision(str(decision).lower()))
        except ValueError as exc:
            raise ValueError(f"非法审批决策: {decision}（仅 approve / reject）") from exc

        run = await self.store.get_run(run_id)
        if run is None:
            raise NotFoundError(f"运行实例不存在: {run_id}")
        if run.status != RunStatus.SUSPENDED:
            raise ConflictError(
                f"运行实例当前状态为 {run.status.value}，不在等待审批（SUSPENDED）"
            )

        pending = await self.store.get_pending_approval(run_id, step_id)
        if pending is None:
            raise NotFoundError(f"未找到待决审批: run={run_id} step={step_id}")

        started = time.perf_counter()
        resolved = await self.store.resolve_approval(
            pending.approval_id, decision_enum.value, comment=comment, approver=approver
        )
        latency_ms = int((time.perf_counter() - started) * 1000)
        self.trace.write_approval(
            run_id=run_id, step_id=step_id, decision=decision_enum.value,
            trace_id=run.trace_id, span_id=new_span_id(),
            parent_id=run.context.get("_trace_span_id"),
            latency_ms=latency_ms, status="ok", comment=comment,
        )

        spec = (parse_workflow_dict(run.spec_json) if run.spec_json
                else await self._load_spec(run.workflow_id))
        step_spec = spec.step_map().get(step_id)
        step_run = await self.store.latest_step_run(run_id, step_id)

        if step_run is not None:
            assert_step_transition(step_run.status, StepStatus.COMPLETED
                                    if decision_enum == ApprovalDecision.APPROVE
                                    else StepStatus.REJECTED)
            if decision_enum == ApprovalDecision.APPROVE:
                step_run.status = StepStatus.COMPLETED
                step_run.output_json = {
                    "approval_id": resolved.approval_id,
                    "decision": decision_enum.value,
                    "comment": comment,
                    "approver": approver,
                    "approved": True,
                }
                next_step = (resolve_next_step(spec, step_id)
                             or (step_spec.next if step_spec else None))
            else:
                step_run.status = StepStatus.REJECTED
                step_run.output_json = {
                    "approval_id": resolved.approval_id,
                    "decision": decision_enum.value,
                    "comment": comment,
                    "approver": approver,
                    "approved": False,
                }
                reject_target = step_spec.reject_target if step_spec else None
                next_step = reject_target
            step_run.finished_at = utc_now_iso()
            step_run.next_step = next_step

            run.context.setdefault("steps", {})[step_id] = {
                "output": step_run.output_json,
                "status": step_run.status.value,
            }

            if decision_enum == ApprovalDecision.REJECT and not reject_target:
                # 无拒绝分支：运行直接失败
                step_run.error = "审批被拒绝且未配置 reject_target"
                assert_run_transition(run.status, RunStatus.FAILED)
                run.status = RunStatus.FAILED
                run.error = "审批被拒绝且未配置 reject_target"
                run.finished_at = utc_now_iso()
                await self.store.checkpoint(run, step_run)
                self.trace.write_workflow_run(
                    run_id=run_id, status="failed", trace_id=run.trace_id,
                    span_id=run.context.get("_trace_span_id"),
                    parent_id=run.context.get("_trace_parent_id"),
                    error=run.error,
                )
                return run

            run.current_step = next_step if next_step != END_STEP else None
            await self.store.checkpoint(run, step_run)

        return await self.resume(run_id)

    # ------------------------------------------------------------------ resume

    async def resume(self, run_id: str) -> WorkflowRun:
        """从断点恢复运行（跳过已完成步骤，继续未完成步骤）。"""
        await self.initialize()
        run = await self.store.get_run(run_id)
        if run is None:
            raise NotFoundError(f"运行实例不存在: {run_id}")
        if run.status == RunStatus.COMPLETED:
            return run
        if run.status == RunStatus.CANCELLED:
            raise ConflictError("运行实例已取消，无法恢复")
        if run.status == RunStatus.SUSPENDED and not run.current_step:
            raise ConflictError("运行实例处于 SUSPENDED 但无当前步骤")

        spec = (parse_workflow_dict(run.spec_json) if run.spec_json
                else await self._load_spec(run.workflow_id))
        run.error = None
        if run.status not in {RunStatus.RUNNING, RunStatus.SUSPENDED}:
            assert_run_transition(run.status, RunStatus.RUNNING)
            run.status = RunStatus.RUNNING
        elif run.status == RunStatus.RUNNING:
            # 恢复假死状态（模拟崩溃后重新载入）
            run.started_at = run.started_at or utc_now_iso()
        return await self.executor.execute_run(run, spec, resume=True)

    async def cancel(self, run_id: str) -> WorkflowRun:
        """取消运行实例。"""
        await self.initialize()
        run = await self.store.get_run(run_id)
        if run is None:
            raise NotFoundError(f"运行实例不存在: {run_id}")
        assert_run_transition(run.status, RunStatus.CANCELLED)
        run.status = RunStatus.CANCELLED
        run.finished_at = utc_now_iso()
        await self.store.update_run(run)
        return run

    # ----------------------------------------------------------------- timeline

    async def timeline(self, run_id: str) -> dict[str, Any]:
        """结构化输出运行实例的步骤生命周期时间序列（按时间排序的 steps/approvals/events）。"""
        run = await self.get_run(run_id)
        if run is None:
            raise NotFoundError(f"运行实例不存在: {run_id}")
        steps = await self.store.list_step_runs(run_id)
        approvals = await self.store.list_approvals(run_id)

        run_started = run.started_at or run.created_at
        run_duration_ms = _duration_ms(run_started, run.finished_at)

        step_items: list[dict[str, Any]] = []
        events: list[dict[str, Any]] = []
        for step in steps:
            duration_ms = _duration_ms(step.started_at, step.finished_at)
            item = {
                "step_run_id": step.step_run_id,
                "step_id": step.step_id,
                "step_type": step.step_type,
                "attempt": step.attempt,
                "status": step.status.value,
                "started_at": step.started_at,
                "finished_at": step.finished_at,
                "duration_ms": duration_ms,
                "error": step.error,
                "next_step": step.next_step,
                "output": step.output_json,
            }
            step_items.append(item)
            events.append(
                {
                    "ts": step.started_at or step.finished_at,
                    "kind": "step",
                    "step_id": step.step_id,
                    "step_type": step.step_type,
                    "attempt": step.attempt,
                    "status": "RUNNING" if step.finished_at is None else step.status.value,
                    "label": f"{step.step_id} started",
                }
            )
            if step.finished_at:
                events.append(
                    {
                        "ts": step.finished_at,
                        "kind": "step",
                        "step_id": step.step_id,
                        "step_type": step.step_type,
                        "attempt": step.attempt,
                        "status": step.status.value,
                        "label": f"{step.step_id} {step.status.value.lower()}",
                    }
                )

        approval_items: list[dict[str, Any]] = []
        for ap in approvals:
            wait_ms = _duration_ms(ap.created_at, ap.resolved_at)
            decision = ap.decision.value if ap.decision is not None else None
            approval_items.append(
                {
                    "approval_id": ap.approval_id,
                    "step_id": ap.step_id,
                    "title": ap.title,
                    "prompt": ap.prompt,
                    "payload": ap.payload,
                    "decision": decision,
                    "comment": ap.comment,
                    "approver": ap.approver,
                    "created_at": ap.created_at,
                    "resolved_at": ap.resolved_at,
                    "wait_ms": wait_ms,
                }
            )
            events.append(
                {
                    "ts": ap.created_at,
                    "kind": "approval",
                    "step_id": ap.step_id,
                    "status": "WAITING_APPROVAL",
                    "label": f"approval requested for {ap.step_id}",
                }
            )
            if ap.resolved_at:
                events.append(
                    {
                        "ts": ap.resolved_at,
                        "kind": "approval",
                        "step_id": ap.step_id,
                        "status": "RESOLVED",
                        "label": f"approval {decision} for {ap.step_id}",
                    }
                )

        def _ts_key(ev: dict[str, Any]) -> str:
            return str(ev.get("ts") or "")

        events.sort(key=_ts_key)
        return {
            "run_id": run.run_id,
            "workflow_id": run.workflow_id,
            "workflow_name": run.workflow_name,
            "status": run.status.value,
            "trace_id": run.trace_id,
            "started_at": run_started,
            "finished_at": run.finished_at,
            "duration_ms": run_duration_ms,
            "current_step": run.current_step,
            "error": run.error,
            "steps": step_items,
            "approvals": approval_items,
            "events": events,
        }

    # ------------------------------------------------------------------ export

    async def export_run(self, run_id: str) -> dict[str, Any]:
        """导出运行全量明细（运行状态 + 步骤明细 + 审批 + 幂等键）。"""
        detail = await self.run_detail(run_id)
        return {
            "exported_at": utc_now_iso(),
            "run_id": run_id,
            **detail,
        }


def _duration_ms(start: str | None, end: str | None) -> float | None:
    """计算两个 ISO8601 时间戳之间的毫秒差；任一端缺失返回 None。"""
    if not start or not end:
        return None
    try:
        from datetime import datetime

        a = datetime.fromisoformat(start.replace("Z", "+00:00"))
        b = datetime.fromisoformat(end.replace("Z", "+00:00"))
    except ValueError:
        return None
    return round(max(0.0, (b - a).total_seconds() * 1000.0), 2)


__all__ = [
    "ConflictError",
    "InvalidStateTransitionError",
    "NotFoundError",
    "WorkflowParseError",
    "WorkflowService",
]
