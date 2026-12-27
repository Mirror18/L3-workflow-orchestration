"""P6 端到端集成测试：逐项核对 `BOUNDARY.md` 的 6 项验收标准。"""

from __future__ import annotations

import json
import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from workflow_engine.api.app import create_app
from workflow_engine.config import load_settings
from workflow_engine.engine.service import WorkflowService
from workflow_engine.parser.yaml_parser import load_workflow_file
from tests.conftest import TEST_DB_URL, TEST_SCHEMA, make_test_store
from workflow_engine.trace import TraceWriter

REPO_ROOT = Path(__file__).resolve().parents[2]
EXAMPLES_DIR = REPO_ROOT / "examples" / "workflows"


def _build_service(tmp_path: Path, tools: dict | None = None) -> WorkflowService:
    settings = load_settings(env={
        "DATABASE_URL": TEST_DB_URL, "AICODING_L3_DB_SCHEMA": TEST_SCHEMA,
        "AICODING_TRACE_DIR": str(tmp_path / "traces"),
        "AICODING_RETRY_BACKOFF_SECONDS": "0",
    })
    service = WorkflowService(settings=settings,
                              store=make_test_store(),
                              trace_writer=TraceWriter(tmp_path / "traces"),
                              tools=tools or {})
    return service


async def _mock_llm_transport() -> httpx.MockTransport:
    """构造 L1 网关的 MockTransport（无需真实网关）。"""
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        model = body.get("model", "mock-model")
        return httpx.Response(200, json={
            "model": model,
            "choices": [{"message": {"role": "assistant",
                                     "content": f"mock-answer: {body['messages'][-1]['content']}"}}],
            "usage": {"prompt_tokens": 12, "completion_tokens": 8},
        })
    return httpx.MockTransport(handler)


pytestmark = pytest.mark.e2e


# =====================================================================
# 1. 持久化：kill 后从第 N 步继续，已完成步骤不重跑
# =====================================================================


@pytest.mark.asyncio
async def test_boundary_1_durable_persistence_after_kill(tmp_path: Path) -> None:
    """验收标准 1（持久化）：kill 进程后重启从断点继续，已完成步骤不重跑。"""
    db_path = tmp_path / "durable.db"
    trace_dir = tmp_path / "traces"
    counter_log = tmp_path / "counters.log"
    env = {**os.environ, "PYTHONPATH": str(REPO_ROOT)}

    proc = subprocess.Popen(
        [sys.executable, "-m", "tests.helpers._crash_worker", str(trace_dir), str(counter_log)],
        env=env, cwd=str(REPO_ROOT),
    )
    try:
        deadline = time.time() + 20
        while time.time() < deadline:
            if counter_log.exists() and "start:s2" in counter_log.read_text(encoding="utf-8"):
                break
            time.sleep(0.05)
        else:
            proc.kill()
            pytest.fail("worker 未在预期时间内进入第 2 步")
        os.kill(proc.pid, signal.SIGKILL)
    finally:
        proc.wait(timeout=10)

    counters: dict = {}

    def make(name: str):
        async def tool(args: dict) -> dict:
            counters[name] = counters.get(name, 0) + 1
            return {"tool": name}
        return tool

    tools = {name: make(name) for name in ("s1", "s2", "s3")}
    service = WorkflowService(
        settings=load_settings(env={"DATABASE_URL": TEST_DB_URL, "AICODING_L3_DB_SCHEMA": TEST_SCHEMA,
                                    "AICODING_TRACE_DIR": str(trace_dir)}),
        store=make_test_store(),
        trace_writer=TraceWriter(trace_dir),
        tools=tools,
    )
    await service.initialize()
    runs = await service.list_runs()
    assert len(runs) == 1
    resumed = await service.resume(runs[0].run_id)

    assert resumed.status.value == "COMPLETED"
    assert counters.get("s1", 0) == 0, "已完成步骤 s1 不得重跑"
    assert counters["s2"] == 1 and counters["s3"] == 1
    await service.close()


# =====================================================================
# 2. 幂等：工具调用步骤在恢复/重试时不重复产生副作用
# =====================================================================


@pytest.mark.asyncio
async def test_boundary_2_idempotent_tool_calls(tmp_path: Path) -> None:
    """验收标准 2（幂等）：同一步骤重复执行只产生一次副作用（幂等键验证）。"""
    calls = {"count": 0}

    async def charge_tool(args: dict) -> dict:
        calls["count"] += 1
        return {"charge_id": f"ch_{calls['count']}", "amount": args["amount"]}

    service = _build_service(tmp_path, tools={"charge": charge_tool})
    await service.initialize()
    record = await service.register_workflow_text("""
name: idempotent_charge
steps:
  - id: charge
    type: tool
    idempotency_key: "{{ inputs.order_id }}"
    params: {tool: charge, args: {amount: "{{ inputs.amount }}"}}
""", workflow_id="wf_idem")
    run = await service.start_run(record.id, inputs={"order_id": "ord_9", "amount": 99})
    assert run.status.value == "COMPLETED"
    assert calls["count"] == 1

    # 直接再次执行同一工具步骤（模拟重试/恢复）：幂等命中，无第二次副作用
    from workflow_engine.steps import StepContext, ToolStepExecutor
    from workflow_engine.models.workflow import StepSpec, StepType

    step_spec = StepSpec(id="charge", type=StepType.TOOL, idempotency_key="{{ inputs.order_id }}",
                         params={"tool": "charge", "args": {"amount": 99}})
    ctx = StepContext(
        run_id=run.run_id, step_id="charge", spec=step_spec,
        variables={"inputs": {"order_id": "ord_9", "amount": 99}},
        settings=service.settings, trace_writer=service.trace,
        idempotency_manager=service.idempotency,
    )
    output = await ToolStepExecutor(tools={"charge": charge_tool}).execute(ctx)

    assert calls["count"] == 1, "幂等命中不得重复执行工具"
    assert output.output.get("idempotency_hit") is True
    assert output.output["charge_id"] == "ch_1"

    record_ = await service.idempotency.check("ord_9")
    assert record_ is not None and record_.status.value == "COMPLETED"
    await service.close()


# =====================================================================
# 3. 重试：注入失败步骤按配置重试，超限后标记失败且可人工重跑
# =====================================================================


@pytest.mark.asyncio
async def test_boundary_3_retry_then_manual_rerun(tmp_path: Path) -> None:
    """验收标准 3（重试）：按配置重试、超限标记失败、人工重跑成功。"""
    state = {"fail": True, "calls": 0}

    async def flaky_tool(args: dict) -> dict:
        state["calls"] += 1
        if state["fail"]:
            raise RuntimeError("下游不稳定")
        return {"recovered": True}

    service = _build_service(tmp_path, tools={"flaky": flaky_tool})
    await service.initialize()
    record = await service.register_workflow_text("""
name: retry_and_rerun
steps:
  - id: flaky
    type: tool
    params: {tool: flaky, idempotent: false}
    retry: {max_retries: 2, backoff: fixed, backoff_seconds: 0}
""", workflow_id="wf_retry")
    run = await service.start_run(record.id)

    assert run.status.value == "FAILED"
    assert state["calls"] == 3, "首次 + max_retries(2) = 3 次尝试"
    latest = await service.store.latest_step_run(run.run_id, "flaky")
    assert latest is not None and latest.attempt == 2
    assert latest.status.value == "FAILED"

    state["fail"] = False
    rerun = await service.resume(run.run_id)
    assert rerun.status.value == "COMPLETED"
    assert state["calls"] == 4
    await service.close()


# =====================================================================
# 4. 审批：审批步骤暂停，approve 后继续，reject 后走拒绝分支
# =====================================================================


@pytest.mark.asyncio
async def test_boundary_4_approval_approve_and_reject(tmp_path: Path) -> None:
    """验收标准 4（审批）：挂起 → approve 继续完成；reject 走拒绝分支。"""
    service = _build_service(tmp_path)
    await service.initialize()
    spec = load_workflow_file(EXAMPLES_DIR / "hitl_approval.yaml")
    record = await service.register_workflow(spec)

    # approve 分支
    run_a = await service.start_run(record.id, inputs={"version": "v1", "change": "新增功能"})
    assert run_a.status.value == "SUSPENDED"
    assert run_a.current_step == "review_gate"
    pending = await service.store.get_pending_approval(run_a.run_id, "review_gate")
    assert pending is not None and "v1" in (pending.title or "")

    resumed_a = await service.submit_approval(run_a.run_id, "review_gate", "approve",
                                              comment="同意", approver="alice")
    assert resumed_a.status.value == "COMPLETED"
    steps_a = {s.step_id: s for s in await service.list_step_runs(run_a.run_id)}
    assert steps_a["deploy"].status.value == "COMPLETED"
    assert "rollback" not in steps_a

    # reject 分支
    run_b = await service.start_run(record.id, inputs={"version": "v2", "change": "风险变更"})
    assert run_b.status.value == "SUSPENDED"
    resumed_b = await service.submit_approval(run_b.run_id, "review_gate", "reject",
                                              comment="风险过高")
    assert resumed_b.status.value == "COMPLETED"
    steps_b = {s.step_id: s for s in await service.list_step_runs(run_b.run_id)}
    assert steps_b["review_gate"].status.value == "REJECTED"
    assert "rollback" in steps_b and "deploy" not in steps_b
    await service.close()


# =====================================================================
# 5. 定时：cron 触发的工作流按计划执行
# =====================================================================


@pytest.mark.asyncio
async def test_boundary_5_cron_schedule_triggers(tmp_path: Path) -> None:
    """验收标准 5（定时）：cron 调度到期后触发工作流执行。"""
    from datetime import UTC, datetime

    from workflow_engine.scheduler.cron import CronScheduler

    service = _build_service(tmp_path)
    await service.initialize()
    await service.register_workflow_text("""
name: cron_target
steps:
  - id: s1
    type: tool
    params: {tool: echo, args: {triggered: true}}
""", workflow_id="wf_cron")

    scheduler = CronScheduler(
        service.store,
        trigger=lambda wf_id, inputs: service.start_run(wf_id, inputs=inputs),
    )
    record = await scheduler.register("wf_cron", "0 8 * * *", inputs={"k": "v"})
    assert record.next_run_at is not None
    record.next_run_at = "2026-12-27T08:00:00Z"
    await service.store.update_schedule(record)

    # 未到期 → 不触发
    assert await scheduler.tick(now=datetime(2026, 12, 27, 7, 0, 0, tzinfo=UTC)) == []
    # 到期 → 触发一次并推进 next_run_at
    fired = await scheduler.tick(now=datetime(2026, 12, 27, 8, 1, 0, tzinfo=UTC))
    assert len(fired) == 1
    assert fired[0]["status"] == "COMPLETED"
    updated = await scheduler.get(record.schedule_id)
    assert updated is not None and updated.last_run_at is not None
    assert updated.next_run_at == "2026-12-28T08:00:00Z"
    assert len(await service.list_runs(workflow_id="wf_cron")) == 1
    await service.close()


# =====================================================================
# 6. 记录：运行详情 API 返回完整步骤状态与输出，支持导出
# =====================================================================


def test_boundary_6_run_detail_and_export_api(tmp_path: Path) -> None:
    """验收标准 6（记录）：运行详情 API 返回完整步骤状态与输出，并支持导出。"""
    service = _build_service(tmp_path)
    app = create_app(settings=service.settings, service=service)
    with TestClient(app) as client:
        assert client.get("/healthz").status_code == 200

        wf_id = client.post("/v1/workflows", json={
            "yaml": (EXAMPLES_DIR / "durable_retry.yaml").read_text(encoding="utf-8")
        }).json()["workflow_id"]

        run = client.post(f"/v1/workflows/{wf_id}/runs", json={"inputs": {}}).json()
        assert run["status"] == "COMPLETED"

        detail = client.get(f"/v1/runs/{run['run_id']}")
        assert detail.status_code == 200
        body = detail.json()
        assert len(body["steps"]) == 3
        assert all(s["status"] == "COMPLETED" for s in body["steps"])
        assert all(s["output_json"] for s in body["steps"])
        assert all(s["started_at"] and s["finished_at"] for s in body["steps"])
        # 步骤链条的输出正确累积：1+2=3 → 3+10=13 → 13+100=113
        outputs = {s["step_id"]: s["output_json"] for s in body["steps"]}
        assert outputs["first"]["sum"] == 3
        assert outputs["flaky"]["sum"] == 13
        assert outputs["final"]["sum"] == 113

        exported = client.get(f"/v1/runs/{run['run_id']}/export")
        assert exported.status_code == 200
        assert len(exported.json()["steps"]) == 3


# =====================================================================
# 7. 串联：layer 间契约（端口/环境变量/CLI/Trace）与示例工作流冒烟
# =====================================================================


@pytest.mark.asyncio
async def test_examples_parse_and_run(tmp_path: Path) -> None:
    """四个示例工作流均可解析；无需外部服务的示例可独立跑通。"""
    service = _build_service(tmp_path)
    await service.initialize()

    for name in ("simple_llm_tool.yaml", "hitl_approval.yaml",
                 "parallel_research.yaml", "durable_retry.yaml"):
        spec = load_workflow_file(EXAMPLES_DIR / name)
        assert spec.steps, f"{name} 解析后无步骤"

    # parallel_research 与 durable_retry 可离线跑通
    for name, wf_inputs in (("parallel_research.yaml", {"topic": "Durable"}),
                            ("durable_retry.yaml", {})):
        spec = load_workflow_file(EXAMPLES_DIR / name)
        record = await service.register_workflow(spec)
        run = await service.start_run(record.id, inputs=wf_inputs)
        assert run.status.value == "COMPLETED", f"{name} 未完成: {run.error}"
    await service.close()


@pytest.mark.asyncio
async def test_llm_example_with_mock_gateway_end_to_end(tmp_path: Path) -> None:
    """simple_llm_tool 示例在 Mock L1 网关下完整跑通（验证 L1 串联契约）。"""
    settings = load_settings(env={
        "DATABASE_URL": TEST_DB_URL, "AICODING_L3_DB_SCHEMA": TEST_SCHEMA,
        "AICODING_TRACE_DIR": str(tmp_path / "traces"),
        "AICODING_GATEWAY_URL": "http://gateway.test/v1",
        "AICODING_GATEWAY_KEY": "test-key",
    })
    transport = await _mock_llm_transport()
    client = httpx.AsyncClient(transport=transport)

    service = WorkflowService(
        settings=settings, store=make_test_store(),
        trace_writer=TraceWriter(tmp_path / "traces"),
    )
    await service.initialize()
    # 注入共享 HTTP 客户端（L1 mock）到执行上下文
    service.executor.settings = settings

    original_build_context = service.executor._build_context

    async def patched_build_context(run, spec, step, attempt):
        context = await original_build_context(run, spec, step, attempt)
        context.http_client = client
        return context

    service.executor._build_context = patched_build_context

    spec = load_workflow_file(EXAMPLES_DIR / "simple_llm_tool.yaml")
    record = await service.register_workflow(spec)
    run = await service.start_run(record.id, inputs={"topic": "什么是 Durable 工作流",
                                                     "strict": True})

    assert run.status.value == "COMPLETED", run.error
    outputs = {s.step_id: s.output_json for s in await service.list_step_runs(run.run_id)}
    assert "mock-answer" in outputs["ask_llm"]["content"]
    assert outputs["format_result"]["echo"]["model"] == "qwen3-0.6b"

    events = service.trace.read_events(trace_id=run.trace_id)
    assert any(e["kind"] == "workflow_step" and e["attrs"].get("step_type") == "llm"
               for e in events)
    await client.aclose()
    await service.close()


def test_serve_contract_ports_and_healthz_via_subprocess(tmp_path: Path) -> None:
    """服务可通过 `wf serve` 启动并在契约端口提供 /healthz（真实子进程）。"""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]

    env = {
        **os.environ,
        "DATABASE_URL": TEST_DB_URL, "AICODING_L3_DB_SCHEMA": TEST_SCHEMA,
        "AICODING_TRACE_DIR": str(tmp_path / "traces"),
        "PYTHONPATH": str(REPO_ROOT),
    }
    proc = subprocess.Popen(
        [sys.executable, "-m", "workflow_engine", "serve", "--host", "127.0.0.1",
         "--port", str(port)],
        env=env, cwd=str(REPO_ROOT), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    try:
        deadline = time.time() + 25
        ok = False
        while time.time() < deadline:
            try:
                response = httpx.get(f"http://127.0.0.1:{port}/healthz", timeout=1.0)
                if response.status_code == 200 and response.json()["status"] == "ok":
                    ok = True
                    break
            except Exception:
                time.sleep(0.2)
        assert ok, "wf serve 未在预期时间内提供 /healthz"

        # 契约端点存在性：POST /v1/workflows 可注册
        wf_response = httpx.post(
            f"http://127.0.0.1:{port}/v1/workflows",
            json={"yaml": "name: smoke\nsteps:\n  - {id: s1, type: tool, params: {tool: echo}}\n"},
            timeout=5.0,
        )
        assert wf_response.status_code == 200
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
