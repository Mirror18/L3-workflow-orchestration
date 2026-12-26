"""条件步骤执行器：安全求值 `expression` 并决定下一跳目标。"""

from __future__ import annotations

from workflow_engine.models.execution import StepOutput
from workflow_engine.parser.expression import ExpressionError, evaluate_expression
from workflow_engine.steps.base import (
    NonRetryableStepError,
    StepContext,
    StepExecutionError,
)


class ConditionStepExecutor:
    """条件分支步骤执行器。"""

    async def execute(self, context: StepContext) -> StepOutput:
        step = context.spec
        expression = step.expression or step.params.get("expression")
        if not expression:
            raise NonRetryableStepError(f"condition 步骤 {step.id} 缺少 expression")

        variables = context.variables_for_expression()
        try:
            result = evaluate_expression(str(expression), variables)
        except ExpressionError as exc:
            raise StepExecutionError(
                f"条件表达式求值失败: {exc}", retryable=False
            ) from exc
        truthy = bool(result)

        on_true = step.params.get("on_true")
        on_false = step.params.get("on_false")
        next_step = on_true if truthy else on_false
        if next_step is None:
            next_step = step.next

        if context.trace_writer is not None:
            context.trace_writer.write_workflow_step(
                run_id=context.run_id, step_id=context.step_id, step_type="condition",
                status="ok", trace_id=context.trace_id, span_id=context.span_id,
                parent_id=context.parent_id, attempt=context.attempt,
                attrs={"expression": str(expression), "result": truthy,
                       "next_step": next_step},
            )

        return StepOutput(
            output={
                "result": truthy,
                "expression": str(expression),
                "branch": "true" if truthy else "false",
            },
            next_step=next_step,
        )


__all__ = ["ConditionStepExecutor"]
