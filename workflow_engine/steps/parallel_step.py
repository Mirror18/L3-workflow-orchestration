"""并行步骤执行器：使用 `asyncio.gather` 并发执行多个分支并汇总结果。

约束：不 import `workflow_engine.engine`；分支的逐步执行通过引擎注入的
`branch_runner` 回调完成（回调需为异步可调用对象：`(branch, context) -> dict`）。
"""

from __future__ import annotations

import asyncio
from typing import Any

from workflow_engine.models.execution import StepOutput
from workflow_engine.steps.base import (
    NonRetryableStepError,
    StepContext,
    StepExecutionError,
)


class ParallelStepExecutor:
    """并行分支步骤执行器。"""

    def __init__(self, branch_runner: Any | None = None) -> None:
        self.branch_runner = branch_runner

    async def execute(self, context: StepContext) -> StepOutput:
        branches = context.spec.branches
        if not branches:
            raise NonRetryableStepError(f"parallel 步骤 {context.step_id} 缺少 branches")
        runner = self.branch_runner or context.branch_runner
        if runner is None:
            raise NonRetryableStepError(
                "parallel 步骤需要引擎注入 branch_runner（无法独立执行分支）"
            )

        started = asyncio.get_running_loop().time()
        tasks = [runner(branch, context) for branch in branches]
        raw_results = await asyncio.gather(*tasks, return_exceptions=True)

        branch_results: dict[str, Any] = {}
        errors: list[str] = []
        for branch, result in zip(branches, raw_results, strict=True):
            if isinstance(result, BaseException):
                message = f"{type(result).__name__}: {result}"
                errors.append(f"分支 {branch.id} 失败: {message}")
                branch_results[branch.id] = {"status": "failed", "error": message}
            else:
                branch_results[branch.id] = {
                    "status": "completed",
                    "output": result,
                }

        latency_ms = int((asyncio.get_running_loop().time() - started) * 1000)
        if context.trace_writer is not None:
            context.trace_writer.write_workflow_step(
                run_id=context.run_id, step_id=context.step_id, step_type="parallel",
                status="error" if errors else "ok", trace_id=context.trace_id,
                span_id=context.span_id, parent_id=context.parent_id,
                attempt=context.attempt, latency_ms=latency_ms,
                error="; ".join(errors) or None,
                attrs={"branches": [b.id for b in branches],
                       "failed": len(errors)},
            )

        if errors:
            raise StepExecutionError("并行分支执行失败: " + "; ".join(errors))

        merged: dict[str, Any] = {}
        for branch_id, info in branch_results.items():
            for step_id, output in (info.get("output") or {}).items():
                merged[f"{branch_id}.{step_id}"] = output

        return StepOutput(output={
            "branches": branch_results,
            "merged": merged,
            "branch_count": len(branches),
        })


__all__ = ["ParallelStepExecutor"]
