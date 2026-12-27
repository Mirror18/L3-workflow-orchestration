"""工具步骤执行器：本地工具 / HTTP 工具调用，默认挂载幂等保护层。"""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

from workflow_engine.models.execution import StepOutput
from workflow_engine.parser.template import render_value
from workflow_engine.steps.base import (
    NonRetryableStepError,
    StepContext,
    StepExecutionError,
)
from workflow_engine.trace import normalize_trace_id

LocalTool = Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]


async def _tool_echo(args: dict[str, Any]) -> dict[str, Any]:
    """本地工具：原样回显参数。"""
    return {"echo": args}


async def _tool_now(args: dict[str, Any]) -> dict[str, Any]:
    """本地工具：返回当前 UTC 时间（带副作用计数器语义，便于幂等验证）。"""
    return {"now": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")}


async def _tool_add(args: dict[str, Any]) -> dict[str, Any]:
    """本地工具：计算 a + b。"""
    try:
        return {"sum": args.get("a", 0) + args.get("b", 0)}
    except TypeError as exc:
        raise StepExecutionError(f"add 工具参数非法: {exc}", retryable=False) from exc


BUILTIN_TOOLS: dict[str, LocalTool] = {
    "echo": _tool_echo,
    "now": _tool_now,
    "add": _tool_add,
}


class ToolStepExecutor:
    """工具步骤执行器（本地工具或 HTTP 工具，带幂等拦截）。"""

    def __init__(self, tools: dict[str, LocalTool] | None = None) -> None:
        self.tools: dict[str, LocalTool] = dict(BUILTIN_TOOLS)
        if tools:
            self.tools.update(tools)

    async def execute(self, context: StepContext) -> StepOutput:
        params = context.spec.params
        variables = context.variables_for_expression()
        args = render_value(params.get("args") or context.input_data, variables)
        if not isinstance(args, dict):
            raise NonRetryableStepError("tool 步骤的 args 必须是对象")

        manager = context.idempotency_manager
        idempotency_enabled = bool(params.get("idempotent", True))
        key: str | None = None
        if manager is not None and idempotency_enabled:
            explicit = None
            if context.spec.idempotency_key:
                explicit = render_value(context.spec.idempotency_key, variables)
            key = manager.make_key(
                run_id=context.run_id,
                step_id=context.step_id,
                params=args,
                explicit=explicit,
            )
            existing = await manager.acquire(key, run_id=context.run_id,
                                              step_id=context.step_id)
            if existing is not None:
                if context.trace_writer is not None:
                    context.trace_writer.write_workflow_step(
                        run_id=context.run_id, step_id=context.step_id, step_type="tool",
                        status="ok", trace_id=context.trace_id, span_id=context.span_id,
                        parent_id=context.parent_id, attempt=context.attempt,
                        latency_ms=0, attrs={"idempotency_hit": True, "key": key},
                    )
                return StepOutput(output={**existing.output_json, "idempotency_hit": True})

        started = time.perf_counter()
        try:
            if params.get("url"):
                result = await self._call_http(context, params, args)
            else:
                tool_name = params.get("tool")
                tool = self.tools.get(str(tool_name))
                if tool is None:
                    raise NonRetryableStepError(f"未注册的本地工具: {tool_name}")
                result = await tool(args)
        except StepExecutionError as exc:
            if manager is not None and key is not None:
                await manager.fail(key, str(exc))
            if context.trace_writer is not None:
                context.trace_writer.write_workflow_step(
                    run_id=context.run_id, step_id=context.step_id, step_type="tool",
                    status="error", trace_id=context.trace_id, span_id=context.span_id,
                    parent_id=context.parent_id, attempt=context.attempt,
                    latency_ms=int((time.perf_counter() - started) * 1000), error=str(exc),
                )
            raise
        except Exception as exc:
            error = StepExecutionError(f"工具执行失败: {exc}")
            if manager is not None and key is not None:
                await manager.fail(key, str(error))
            if context.trace_writer is not None:
                context.trace_writer.write_workflow_step(
                    run_id=context.run_id, step_id=context.step_id, step_type="tool",
                    status="error", trace_id=context.trace_id, span_id=context.span_id,
                    parent_id=context.parent_id, attempt=context.attempt,
                    latency_ms=int((time.perf_counter() - started) * 1000), error=str(error),
                )
            raise error from exc

        latency_ms = int((time.perf_counter() - started) * 1000)
        if manager is not None and key is not None:
            await manager.commit(key, result)
        if context.trace_writer is not None:
            context.trace_writer.write_workflow_step(
                run_id=context.run_id, step_id=context.step_id, step_type="tool",
                status="ok", trace_id=context.trace_id, span_id=context.span_id,
                parent_id=context.parent_id, attempt=context.attempt,
                latency_ms=latency_ms, attrs={"idempotency_hit": False,
                                             "key": key, "tool": params.get("tool")},
            )
        return StepOutput(output=result)

    async def _call_http(self, context: StepContext, params: dict[str, Any],
                         args: dict[str, Any]) -> dict[str, Any]:
        """执行 HTTP 工具调用。"""
        settings = context.settings
        url = render_value(params["url"], context.variables_for_expression())
        method = str(params.get("method", "POST")).upper()
        headers = {
            "Content-Type": "application/json",
            "X-Trace-Id": normalize_trace_id(context.trace_id),
        }
        if context.span_id:
            headers["X-Parent-Span-Id"] = context.span_id
        headers.update(params.get("headers") or {})
        timeout = context.spec.timeout_seconds or (
            settings.http_timeout_seconds if settings else 30.0
        )
        client = await context.client()
        try:
            if method == "GET":
                response = await client.get(url, headers=headers, params=args, timeout=timeout)
            else:
                response = await client.request(
                    method, url, headers=headers, json=args, timeout=timeout
                )
        except Exception as exc:
            raise StepExecutionError(f"HTTP 工具调用失败: {exc}") from exc
        if response.status_code >= 400:
            retryable = response.status_code >= 500 or response.status_code == 429
            raise StepExecutionError(
                f"HTTP 工具返回 {response.status_code}: {response.text[:300]}",
                retryable=retryable,
            )
        try:
            body = response.json()
        except Exception:
            body = {"text": response.text}
        return body if isinstance(body, dict) else {"result": body}


__all__ = ["BUILTIN_TOOLS", "ToolStepExecutor"]
