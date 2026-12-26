"""人工审批步骤执行器：生成审批请求并使步骤进入 WAITING_APPROVAL 挂起态。

注意：本模块不得 import `workflow_engine.engine`，仅依赖 `models/` 与 `steps/base`。
真正的挂起落库与唤醒由引擎（executor/service）完成，本执行器只负责产生审批载荷。
"""

from __future__ import annotations

from workflow_engine.models.approval import ApprovalDecision, ApprovalRequest
from workflow_engine.models.execution import StepOutput, StepStatus
from workflow_engine.parser.template import render_value
from workflow_engine.steps.base import StepContext


class ApprovalStepExecutor:
    """审批步骤执行器：暂停工作流等待人工决策。"""

    async def execute(self, context: StepContext) -> StepOutput:
        variables = context.variables_for_expression()
        params = context.spec.params

        title = render_value(params.get("title") or context.spec.name or "人工审批", variables)
        prompt = render_value(
            params.get("prompt") or context.spec.description or "请确认是否继续执行", variables
        )
        payload = render_value(params.get("payload") or {}, variables)

        request = ApprovalRequest(
            run_id=context.run_id,
            step_id=context.step_id,
            title=str(title),
            prompt=str(prompt),
            payload=payload if isinstance(payload, dict) else {"value": payload},
        )

        if context.trace_writer is not None:
            context.trace_writer.write_approval(
                run_id=context.run_id, step_id=context.step_id, decision=None,
                trace_id=context.trace_id, parent_id=context.parent_id,
                status="suspended", comment=None,
            )

        # 通过 StepOutput 携带审批请求，由引擎负责落库与状态流转
        return StepOutput(
            output={
                "approval_id": request.approval_id,
                "title": request.title,
                "prompt": request.prompt,
                "payload": request.payload,
                "awaiting": True,
            },
            status=StepStatus.WAITING_APPROVAL,
        )


def build_approval_request(context: StepContext) -> ApprovalRequest:
    """构造审批请求对象（供引擎或测试直接复用）。"""
    variables = context.variables_for_expression()
    params = context.spec.params
    payload = render_value(params.get("payload") or {}, variables)
    return ApprovalRequest(
        run_id=context.run_id,
        step_id=context.step_id,
        title=str(render_value(params.get("title") or context.spec.name or "人工审批",
                               variables)),
        prompt=str(render_value(
            params.get("prompt") or context.spec.description or "请确认是否继续执行", variables)),
        payload=payload if isinstance(payload, dict) else {"value": payload},
    )


def resolve_branch_target(spec: object, decision: ApprovalDecision,
                          approved_target: str | None = None) -> str | None:
    """根据审批决策返回下一跳目标。

    Args:
        spec: 审批步骤定义（`StepSpec`）。
        decision: 审批决策。
        approved_target: approve 时优先使用的目标（缺省取 `spec.next`）。

    Returns:
        下一跳步骤 ID；`None` 表示结束或无拒绝分支。
    """
    if decision == ApprovalDecision.APPROVE:
        return approved_target or getattr(spec, "next", None)
    reject_target = getattr(spec, "reject_target", None)
    return reject_target


__all__ = [
    "ApprovalStepExecutor",
    "build_approval_request",
    "resolve_branch_target",
]
