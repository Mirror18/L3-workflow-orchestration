"""P2 测试：各类步骤执行器在 Stub 环境下的调用验证（不触达真实 L1/L2）。"""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from workflow_engine.config import load_settings
from workflow_engine.idempotency.manager import IdempotencyManager
from workflow_engine.models.workflow import StepSpec, StepType, WorkflowSpec
from workflow_engine.parser.yaml_parser import parse_workflow_text
from workflow_engine.steps import (
    AgentStepExecutor,
    ConditionStepExecutor,
    LLMStepExecutor,
    StepContext,
    StepExecutionError,
    ToolStepExecutor,
)
from workflow_engine.store.sqlite import SQLiteStore
from workflow_engine.trace import TraceWriter


def _settings(tmp_path) -> Any:
    return load_settings(env={
        "AICODING_GATEWAY_URL": "http://gateway.test/v1",
        "AICODING_GATEWAY_KEY": "test-key",
        "AICODING_AGENT_URL": "http://agent.test",
        "AICODING_TRACE_DIR": str(tmp_path / "traces"),
    })


def _context(step: StepSpec, *, tmp_path, client: httpx.AsyncClient | None = None,
             variables: dict | None = None, manager: Any = None) -> StepContext:
    return StepContext(
        run_id="run_0123456789abcdef",
        step_id=step.id,
        spec=step,
        input_data=variables or {},
        variables=variables or {},
        trace_id="tr_0123456789abcdef",
        span_id="sp_0123456789abcdef",
        settings=_settings(tmp_path),
        trace_writer=TraceWriter(tmp_path / "traces"),
        http_client=client,
        idempotency_manager=manager,
    )


# --------------------------- llm step ---------------------------


@pytest.mark.asyncio
async def test_llm_step_calls_gateway_and_parses(tmp_path) -> None:
    """LLM 步骤调用 L1 `/v1/chat/completions` 并解析内容与 usage。"""
    captured: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["auth"] = request.headers.get("authorization")
        captured["trace"] = request.headers.get("x-trace-id")
        captured["body"] = json.loads(request.content)
        return httpx.Response(200, json={
            "model": "stub-model",
            "choices": [{"message": {"role": "assistant", "content": "你好世界"}}],
            "usage": {"prompt_tokens": 11, "completion_tokens": 7},
        })

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    step = StepSpec(id="ask", type=StepType.LLM,
                    params={"prompt": "说你好", "system": "你是助手", "temperature": 0.2})
    output = await LLMStepExecutor().execute(_context(step, tmp_path=tmp_path,
                                                      client=client))
    await client.aclose()

    assert captured["url"] == "http://gateway.test/v1/chat/completions"
    assert captured["auth"] == "Bearer test-key"
    assert captured["trace"] == "tr_0123456789abcdef"
    assert captured["body"]["messages"][0] == {"role": "system", "content": "你是助手"}
    assert captured["body"]["messages"][1] == {"role": "user", "content": "说你好"}
    assert captured["body"]["temperature"] == 0.2
    assert output.output["content"] == "你好世界"
    assert output.output["usage"]["prompt_tokens"] == 11


@pytest.mark.asyncio
async def test_llm_step_renders_prompt_template(tmp_path) -> None:
    """LLM 步骤支持 prompt 模板变量渲染。"""
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        content = body["messages"][-1]["content"]
        return httpx.Response(200, json={
            "model": "stub", "choices": [{"message": {"content": f"echo:{content}"}}],
            "usage": {}})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    step = StepSpec(id="ask", type=StepType.LLM,
                    params={"prompt": "问题: {{ inputs.q }}"})
    ctx = _context(step, tmp_path=tmp_path, client=client,
                   variables={"inputs": {"q": "什么是 Durable"}})
    output = await LLMStepExecutor().execute(ctx)
    await client.aclose()
    assert output.output["content"] == "echo:问题: 什么是 Durable"


@pytest.mark.asyncio
async def test_llm_step_error_status_handling(tmp_path) -> None:
    """L1 返回 500 时抛出可重试错误，返回 400 时为不可重试错误。"""
    for status, retryable in ((500, True), (400, False)):
        def handler(request: httpx.Request, status=status) -> httpx.Response:
            return httpx.Response(status, text="upstream error")

        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        step = StepSpec(id="ask", type=StepType.LLM, params={"prompt": "hi"})
        with pytest.raises(StepExecutionError) as exc:
            await LLMStepExecutor().execute(_context(step, tmp_path=tmp_path,
                                                     client=client))
        await client.aclose()
        assert exc.value.retryable is retryable


# --------------------------- tool step ---------------------------


@pytest.mark.asyncio
async def test_tool_step_local_builtin(tmp_path) -> None:
    """本地内置工具执行（add）。"""
    step = StepSpec(id="calc", type=StepType.TOOL,
                    params={"tool": "add", "args": {"a": 2, "b": 3}})
    output = await ToolStepExecutor().execute(_context(step, tmp_path=tmp_path))
    assert output.output == {"sum": 5}


@pytest.mark.asyncio
async def test_tool_step_unknown_tool_non_retryable(tmp_path) -> None:
    """未知本地工具抛不可重试错误。"""
    step = StepSpec(id="x", type=StepType.TOOL, params={"tool": "nope"})
    with pytest.raises(StepExecutionError) as exc:
        await ToolStepExecutor().execute(_context(step, tmp_path=tmp_path))
    assert exc.value.retryable is False


@pytest.mark.asyncio
async def test_tool_step_http_with_idempotency(tmp_path) -> None:
    """HTTP 工具调用 + 幂等拦截：重复执行只发一次请求。"""
    calls = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["count"] += 1
        return httpx.Response(200, json={"order_id": "ord_1", "attempt": calls["count"]})

    db_path = tmp_path / "store.db"
    store = SQLiteStore(str(db_path))
    await store.initialize()
    manager = IdempotencyManager(store)
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    step = StepSpec(id="create_order", type=StepType.TOOL,
                    params={"url": "http://tool.test/orders", "args": {"sku": "A1"}})

    first = await ToolStepExecutor().execute(
        _context(step, tmp_path=tmp_path, client=client, manager=manager))
    second = await ToolStepExecutor().execute(
        _context(step, tmp_path=tmp_path, client=client, manager=manager))

    assert calls["count"] == 1
    assert first.output["order_id"] == "ord_1"
    assert second.output["order_id"] == "ord_1"
    assert second.output.get("idempotency_hit") is True

    await client.aclose()
    await store.close()


@pytest.mark.asyncio
async def test_tool_step_explicit_idempotency_key(tmp_path) -> None:
    """显式幂等键模板（引用 inputs）生效。"""
    calls = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["count"] += 1
        return httpx.Response(200, json={"n": calls["count"]})

    store = SQLiteStore(str(tmp_path / "s.db"))
    await store.initialize()
    manager = IdempotencyManager(store)
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    step = StepSpec(id="pay", type=StepType.TOOL, idempotency_key="{{ inputs.order_id }}",
                    params={"url": "http://tool.test/pay", "args": {"amount": 5}})
    variables = {"inputs": {"order_id": "ord_42"}}

    await ToolStepExecutor().execute(
        _context(step, tmp_path=tmp_path, client=client, manager=manager,
                 variables=variables))
    await ToolStepExecutor().execute(
        _context(step, tmp_path=tmp_path, client=client, manager=manager,
                 variables=variables))

    assert calls["count"] == 1
    record = await manager.check("ord_42")
    assert record is not None and record.status.value == "COMPLETED"
    await client.aclose()
    await store.close()


@pytest.mark.asyncio
async def test_tool_step_custom_local_tool(tmp_path) -> None:
    """支持注入自定义本地工具。"""
    async def custom(args: dict) -> dict:
        return {"doubled": args["value"] * 2}

    step = StepSpec(id="dbl", type=StepType.TOOL,
                    params={"tool": "double", "args": {"value": 21}})
    executor = ToolStepExecutor(tools={"double": custom})
    output = await executor.execute(_context(step, tmp_path=tmp_path))
    assert output.output == {"doubled": 42}


# --------------------------- agent step ---------------------------


@pytest.mark.asyncio
async def test_agent_step_calls_l2_with_trace_id(tmp_path) -> None:
    """Agent 步骤调用 L2 `/v1/runs` 并透传 trace_id。"""
    captured: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["body"] = json.loads(request.content)
        captured["trace"] = request.headers.get("x-trace-id")
        return httpx.Response(200, json={
            "run_id": "run_l2", "status": "completed", "final_answer": "42",
            "tool_calls": [], "usage": {"total_tokens": 30},
            "trace_id": "tr_0123456789abcdef",
        })

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    step = StepSpec(id="agent_task", type=StepType.AGENT,
                    params={"task": "查询 {{ inputs.topic }}", "max_turns": 3})
    ctx = _context(step, tmp_path=tmp_path, client=client,
                   variables={"inputs": {"topic": "天气"}})
    output = await AgentStepExecutor().execute(ctx)
    await client.aclose()

    assert captured["url"] == "http://agent.test/v1/runs"
    assert captured["body"]["task"] == "查询 天气"
    assert captured["body"]["max_turns"] == 3
    assert captured["body"]["trace_id"] == "tr_0123456789abcdef"
    assert captured["trace"] == "tr_0123456789abcdef"
    assert output.output["final_answer"] == "42"
    assert output.output["run_id"] == "run_l2"


@pytest.mark.asyncio
async def test_agent_step_http_error(tmp_path) -> None:
    """L2 返回 503 时抛可重试错误。"""
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, text="agent busy")

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    step = StepSpec(id="a", type=StepType.AGENT, params={"task": "x"})
    with pytest.raises(StepExecutionError) as exc:
        await AgentStepExecutor().execute(_context(step, tmp_path=tmp_path,
                                                   client=client))
    await client.aclose()
    assert exc.value.retryable is True


# --------------------------- condition step ---------------------------


@pytest.mark.asyncio
async def test_condition_step_true_and_false(tmp_path) -> None:
    """条件步骤按表达式结果选择下一跳。"""
    spec = parse_workflow_text("""
name: cond
steps:
  - id: c
    type: condition
    expression: "steps.judge.output.score >= 80"
    params: {on_true: high, on_false: low}
  - id: high
    type: tool
    params: {tool: echo}
  - id: low
    type: tool
    params: {tool: echo}
""")
    step = spec.step_map()["c"]
    variables_high = {"steps": {"judge": {"output": {"score": 90}}}}
    output = await ConditionStepExecutor().execute(
        _context(step, tmp_path=tmp_path, variables=variables_high))
    assert output.output["result"] is True
    assert output.next_step == "high"

    variables_low = {"steps": {"judge": {"output": {"score": 10}}}}
    output_low = await ConditionStepExecutor().execute(
        _context(step, tmp_path=tmp_path, variables=variables_low))
    assert output_low.output["result"] is False
    assert output_low.next_step == "low"


@pytest.mark.asyncio
async def test_condition_step_invalid_expression_non_retryable(tmp_path) -> None:
    """非法条件表达式抛不可重试错误。"""
    step = StepSpec(id="c", type=StepType.CONDITION, expression="__import__('os')")
    with pytest.raises(StepExecutionError) as exc:
        await ConditionStepExecutor().execute(_context(step, tmp_path=tmp_path))
    assert exc.value.retryable is False


# --------------------------- trace on step ---------------------------


@pytest.mark.asyncio
async def test_step_writes_trace_events(tmp_path) -> None:
    """步骤执行写入 workflow_step Trace 事件。"""
    step = StepSpec(id="calc", type=StepType.TOOL,
                    params={"tool": "add", "args": {"a": 1, "b": 1}})
    ctx = _context(step, tmp_path=tmp_path)
    await ToolStepExecutor().execute(ctx)
    events = ctx.trace_writer.read_events(trace_id="tr_0123456789abcdef")
    assert len(events) == 1
    assert events[0]["kind"] == "workflow_step"
    assert events[0]["attrs"]["step_id"] == "calc"
    assert events[0]["status"] == "ok"
