"""LLM 步骤执行器：调用 L1 模型网关 `/v1/chat/completions`。"""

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

def _unwrap_payload(data):
    """兼容统一包络与旧版原生响应（独立进程/部署场景无需额外 PYTHONPATH）。"""
    if isinstance(data, dict) and {"code", "message", "data", "trace_id"}.issubset(data.keys()):
        return data["data"]
    return data



def _build_messages(context: StepContext, variables: dict[str, Any]) -> list[dict[str, Any]]:
    """从 params 构造 OpenAI 兼容 messages 列表。"""
    params = context.spec.params
    if params.get("messages"):
        rendered = render_value(params["messages"], variables)
        if not isinstance(rendered, list):
            raise NonRetryableStepError("params.messages 必须是消息列表")
        return rendered
    prompt = params.get("prompt")
    if prompt is None:
        raise NonRetryableStepError("llm 步骤需提供 params.prompt 或 params.messages")
    rendered_prompt = render_value(prompt, variables)
    messages: list[dict[str, Any]] = []
    if params.get("system"):
        messages.append({"role": "system", "content": render_value(params["system"], variables)})
    messages.append({"role": "user", "content": str(rendered_prompt)})
    return messages


class LLMStepExecutor:
    """调用 L1 模型网关的步骤执行器。"""

    async def execute(self, context: StepContext) -> StepOutput:
        settings = context.settings
        if settings is None:
            raise NonRetryableStepError("llm 步骤缺少运行配置（settings）")
        variables = context.variables_for_expression()
        messages = _build_messages(context, variables)

        payload: dict[str, Any] = {
            "model": context.spec.params.get("model") or settings.default_model,
            "messages": messages,
        }
        for key in ("temperature", "top_p", "max_tokens"):
            if key in context.spec.params:
                payload[key] = context.spec.params[key]

        headers = {"Content-Type": "application/json", "X-Trace-Id": normalize_trace_id(
            context.trace_id)}
        if context.span_id:
            headers["X-Parent-Span-Id"] = context.span_id
        if settings.gateway_key:
            headers["Authorization"] = f"Bearer {settings.gateway_key}"

        url = f"{settings.gateway_url}/chat/completions"
        started = time.perf_counter()
        try:
            client = await context.client()
            response = await client.post(
                url, json=payload, headers=headers,
                timeout=context.spec.timeout_seconds or settings.request_timeout_seconds,
            )
        except Exception as exc:
            raise StepExecutionError(f"调用 L1 模型网关失败: {exc}") from exc

        latency_ms = int((time.perf_counter() - started) * 1000)
        if response.status_code >= 400:
            body = response.text[:500]
            retryable = response.status_code >= 500 or response.status_code == 429
            error = StepExecutionError(
                f"L1 模型网关返回 {response.status_code}: {body}", retryable=retryable
            )
            if context.trace_writer is not None:
                context.trace_writer.write_workflow_step(
                    run_id=context.run_id, step_id=context.step_id, step_type="llm",
                    status="error", trace_id=context.trace_id, span_id=context.span_id,
                    parent_id=context.parent_id, attempt=context.attempt,
                    latency_ms=latency_ms, error=str(error),
                    model=payload["model"],
                )
            raise error

        data = _unwrap_payload(response.json())
        choices = data.get("choices") or []
        content = ""
        if choices:
            content = (choices[0].get("message") or {}).get("content", "")
        usage = data.get("usage") or {}
        input_tokens = int(usage.get("prompt_tokens", 0))
        output_tokens = int(usage.get("completion_tokens", 0))

        if context.trace_writer is not None:
            context.trace_writer.write_workflow_step(
                run_id=context.run_id, step_id=context.step_id, step_type="llm",
                status="ok", trace_id=context.trace_id, span_id=context.span_id,
                parent_id=context.parent_id, attempt=context.attempt,
                latency_ms=latency_ms, model=data.get("model") or payload["model"],
                input_tokens=input_tokens, output_tokens=output_tokens,
            )

        return StepOutput(
            output={
                "content": content,
                "model": data.get("model") or payload["model"],
                "usage": usage,
                "raw": data,
            }
        )


__all__ = ["LLMStepExecutor"]
