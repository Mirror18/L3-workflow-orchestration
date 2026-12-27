"""Agent 步骤执行器：调用 L2 Agent 运行时 `/v1/runs`。"""

from __future__ import annotations

import time
from typing import Any

from workflow_engine.models.execution import StepOutput
from workflow_engine.parser.template import render_value
from workflow_engine.steps.base import (
    NonRetryableStepError,
    StepContext,
    StepExecutionError,
)
from workflow_engine.trace import normalize_trace_id


class AgentStepExecutor:
    """调用 L2 Agent 运行时的步骤执行器。"""

    async def execute(self, context: StepContext) -> StepOutput:
        settings = context.settings
        if settings is None:
            raise NonRetryableStepError("agent 步骤缺少运行配置（settings）")
        variables = context.variables_for_expression()
        params = context.spec.params

        task = params.get("task")
        if not task:
            raise NonRetryableStepError("agent 步骤需提供 params.task")
        rendered_task = render_value(task, variables)

        payload: dict[str, Any] = {
            "task": str(rendered_task),
            "trace_id": normalize_trace_id(context.trace_id),
        }
        for key in ("model", "tools_allow", "tools_deny", "max_turns"):
            if key in params:
                payload[key] = render_value(params[key], variables)

        # 层间契约：AICODING_AGENT_URL 指向服务根地址（默认 http://127.0.0.1:8200），
        # L2 的运行业务接口为 POST /v1/runs（与 docs/integration.md §3 一致）。
        agent_base = settings.agent_url.rstrip("/")
        if not agent_base.endswith("/v1"):
            agent_base = f"{agent_base}/v1"
        url = f"{agent_base}/runs"
        started = time.perf_counter()
        try:
            client = await context.client()
            response = await client.post(
                url, json=payload,
                headers={
                    "Content-Type": "application/json",
                    "X-Trace-Id": normalize_trace_id(context.trace_id),
                    **({"X-Parent-Span-Id": context.span_id} if context.span_id else {}),
                },
                timeout=context.spec.timeout_seconds or settings.request_timeout_seconds,
            )
        except Exception as exc:
            raise StepExecutionError(f"调用 L2 Agent 运行时失败: {exc}") from exc

        latency_ms = int((time.perf_counter() - started) * 1000)
        if response.status_code >= 400:
            error = StepExecutionError(
                f"L2 Agent 运行时返回 {response.status_code}: {response.text[:300]}",
                retryable=response.status_code >= 500 or response.status_code == 429,
            )
            if context.trace_writer is not None:
                context.trace_writer.write_workflow_step(
                    run_id=context.run_id, step_id=context.step_id, step_type="agent",
                    status="error", trace_id=context.trace_id, span_id=context.span_id,
                    parent_id=context.parent_id, attempt=context.attempt,
                    latency_ms=latency_ms, error=str(error),
                )
            raise error

        data = response.json()
        if context.trace_writer is not None:
            context.trace_writer.write_workflow_step(
                run_id=context.run_id, step_id=context.step_id, step_type="agent",
                status="ok", trace_id=context.trace_id, span_id=context.span_id,
                parent_id=context.parent_id, attempt=context.attempt, latency_ms=latency_ms,
                attrs={"agent_run_id": data.get("run_id")},
            )
        return StepOutput(
            output={
                "run_id": data.get("run_id"),
                "status": data.get("status"),
                "final_answer": data.get("final_answer"),
                "tool_calls": data.get("tool_calls") or [],
                "usage": data.get("usage") or {},
                "trace_id": data.get("trace_id") or payload["trace_id"],
                "raw": data,
            }
        )


__all__ = ["AgentStepExecutor"]
