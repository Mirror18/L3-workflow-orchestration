"""P4 测试：Durable 断点恢复（崩溃续跑、已完成步骤不重跑、孤儿步骤重拾）。"""

from __future__ import annotations

from pathlib import Path

import pytest

from workflow_engine.config import load_settings
from workflow_engine.engine.recovery import RecoveryManager
from workflow_engine.engine.service import WorkflowService
from workflow_engine.models.execution import RunStatus, StepRun, StepStatus, WorkflowRun
from workflow_engine.parser.yaml_parser import parse_workflow_dict
from workflow_engine.store.sqlite import SQLiteStore
from workflow_engine.trace import TraceWriter

CRASH_YAML = """
name: crash_recovery
steps:
  - id: s1
    type: tool
    params: {tool: count1, idempotent: false}
  - id: s2
    type: tool
    params: {tool: count2, idempotent: false}
  - id: s3
    type: tool
    params: {tool: count3, idempotent: false}
  - id: s4
    type: tool
    params: {tool: count4, idempotent: false}
"""


def _counting_tools(counters: dict, *, crash_on: str | None = None):
    """构造计数工具组；`crash_on` 指定的工具会模拟进程崩溃（抛 BaseException）。"""

    def make(name: str):
        async def tool(args: dict) -> dict:
            counters[name] = counters.get(name, 0) + 1
            if crash_on == name:
                raise RuntimeError(f"模拟崩溃于 {name}")
            return {"tool": name, "calls": counters[name]}
        return tool

    return {name: make(name) for name in ("count1", "count2", "count3", "count4")}


async def _build_service(tmp_path, tools: dict) -> WorkflowService:
    settings = load_settings(env={
        "DATABASE_URL": f"sqlite:///{tmp_path / 'wf.db'}",
        "AICODING_TRACE_DIR": str(tmp_path / "traces"),
        "AICODING_RETRY_BACKOFF_SECONDS": "0",
    })
    service = WorkflowService(settings=settings,
                              store=SQLiteStore(str(tmp_path / "wf.db")),
                              trace_writer=TraceWriter(tmp_path / "traces"),
                              tools=tools)
    await service.initialize()
    return service


@pytest.mark.asyncio
async def test_crash_mid_workflow_resume_skips_completed(tmp_path) -> None:
    """核心验收：第 3 步崩溃后重新初始化服务并 resume，前 2 步不重跑并最终完成。"""
    counters: dict = {}
    tools = _counting_tools(counters, crash_on="count3")
    service = await _build_service(tmp_path, tools)
    record = await service.register_workflow_text(CRASH_YAML)
    run = await service.start_run(record.id)

    # 前两步成功，第 3 步失败 → 运行 FAILED
    assert run.status == RunStatus.FAILED
    assert counters["count1"] == 1 and counters["count2"] == 1
    assert counters["count3"] == 1
    assert "count3" not in counters or counters["count3"] == 1

    # 模拟进程重启：全新 Service 实例（同一数据库文件）
    tools_ok = _counting_tools(counters, crash_on=None)
    restarted = await _build_service(tmp_path, tools_ok)
    resumed = await restarted.resume(run.run_id)

    assert resumed.status == RunStatus.COMPLETED
    assert counters["count1"] == 1, "第 1 步不得重复执行"
    assert counters["count2"] == 1, "第 2 步不得重复执行"
    assert counters["count4"] == 1, "第 4 步应执行"
    await restarted.close()
    await service.close()


@pytest.mark.asyncio
async def test_running_state_crash_simulation_resumes_from_orphan(tmp_path) -> None:
    """模拟 kill：运行停在 RUNNING，第 2 步为孤儿（RUNNING），resume 从该步继续。"""
    counters: dict = {}
    tools = _counting_tools(counters)
    service = await _build_service(tmp_path, tools)
    record = await service.register_workflow_text(CRASH_YAML)

    # 手工构造"崩溃现场"：run 处于 RUNNING，s1 完成，s2 处于 RUNNING（孤儿）
    run = WorkflowRun(
        workflow_id=record.id,
        workflow_name=record.name,
        status=RunStatus.RUNNING,
        context={"inputs": {}, "steps": {"s1": {"output": {"tool": "count1",
                                                          "calls": 1},
                                                "status": "COMPLETED"}}},
        current_step="s2",
    )
    run.spec_json = record.spec_json
    await service.store.create_run(run)
    await service.store.save_step_run(StepRun(
        run_id=run.run_id, step_id="s1", step_type="tool",
        status=StepStatus.COMPLETED, attempt=0,
        output_json={"tool": "count1", "calls": 1}, next_step="s2",
        started_at="2026-12-27T00:00:00Z", finished_at="2026-12-27T00:00:01Z",
    ))
    await service.store.save_step_run(StepRun(
        run_id=run.run_id, step_id="s2", step_type="tool",
        status=StepStatus.RUNNING, attempt=0, output_json={},
        started_at="2026-12-27T00:00:02Z",
    ))

    manager = RecoveryManager(service.store)
    spec = parse_workflow_dict(record.spec_json)
    state = await manager.analyze(run, spec)

    assert set(state.completed_steps) == {"s1"}
    assert [o.step_id for o in state.orphan_steps] == ["s2"]
    assert state.next_step == "s2"
    assert state.context["steps"]["s1"]["output"]["calls"] == 1

    # 全新服务实例恢复
    restarted = await _build_service(tmp_path, tools)
    resumed = await restarted.resume(run.run_id)
    assert resumed.status == RunStatus.COMPLETED
    assert counters.get("count1", 0) == 0, "已完成步骤 s1 不得重跑"
    assert counters["count2"] == 1 and counters["count3"] == 1 and counters["count4"] == 1
    await restarted.close()
    await service.close()


@pytest.mark.asyncio
async def test_recovery_manager_detects_incomplete_runs(tmp_path) -> None:
    """恢复管理器检测未完成运行（RUNNING/SUSPENDED/PENDING）。"""
    counters: dict = {}
    service = await _build_service(tmp_path, _counting_tools(counters))
    record = await service.register_workflow_text(CRASH_YAML)

    pending = WorkflowRun(workflow_id=record.id, status=RunStatus.PENDING)
    suspended = WorkflowRun(workflow_id=record.id, status=RunStatus.SUSPENDED)
    done = WorkflowRun(workflow_id=record.id, status=RunStatus.COMPLETED)
    for item in (pending, suspended, done):
        await service.store.create_run(item)

    manager = RecoveryManager(service.store)
    incomplete = await manager.detect_incomplete_runs()
    ids = {r.run_id for r in incomplete}
    assert pending.run_id in ids and suspended.run_id in ids
    assert done.run_id not in ids
    await service.close()


@pytest.mark.asyncio
async def test_recovery_reuses_idempotency_cache_for_orphan(tmp_path) -> None:
    """孤儿步骤若幂等键已 COMPLETED，恢复时判定为复用缓存而非重跑。"""
    counters: dict = {}
    service = await _build_service(tmp_path, _counting_tools(counters))
    orphan = StepRun(run_id="run_x", step_id="s2", step_type="tool",
                     status=StepStatus.RUNNING, attempt=0,
                     output_json={"idempotency_key": "idem_run_x_s2_abc"})

    manager = RecoveryManager(service.store)
    assert await manager.decide_orphan_action(orphan, service.idempotency) == "rerun"

    await service.idempotency.acquire("idem_run_x_s2_abc", run_id="run_x", step_id="s2")
    await service.idempotency.commit("idem_run_x_s2_abc", {"result": 1})
    assert (await manager.decide_orphan_action(
        orphan, service.idempotency)) == "reuse_cache"
    await service.close()


@pytest.mark.asyncio
async def test_resume_completed_run_is_noop(tmp_path) -> None:
    """对已完成运行执行 resume 幂等返回（不重复执行步骤）。"""
    counters: dict = {}
    service = await _build_service(tmp_path, _counting_tools(counters))
    record = await service.register_workflow_text(CRASH_YAML)
    run = await service.start_run(record.id)
    assert run.status == RunStatus.COMPLETED

    again = await service.resume(run.run_id)
    assert again.status == RunStatus.COMPLETED
    assert all(value == 1 for value in counters.values())
    await service.close()


@pytest.mark.asyncio
async def test_resume_skips_rejected_and_skipped_terminal_steps(tmp_path) -> None:
    """SKIPPED / REJECTED 步骤同样被恢复流程严格跳过。"""
    counters: dict = {}
    service = await _build_service(tmp_path, _counting_tools(counters))
    record = await service.register_workflow_text(CRASH_YAML)
    run = WorkflowRun(workflow_id=record.id, status=RunStatus.RUNNING,
                      context={"inputs": {}, "steps": {}}, current_step="s1")
    run.spec_json = record.spec_json
    await service.store.create_run(run)
    await service.store.save_step_run(StepRun(
        run_id=run.run_id, step_id="s1", step_type="tool", status=StepStatus.SKIPPED,
        attempt=0, output_json={}, next_step="s2",
        started_at="2026-12-27T00:00:00Z", finished_at="2026-12-27T00:00:01Z",
    ))

    manager = RecoveryManager(service.store)
    spec = parse_workflow_dict(record.spec_json)
    state = await manager.analyze(run, spec)
    assert "s1" in state.completed_steps
    assert state.next_step == "s2"

    resumed = await service.resume(run.run_id)
    assert resumed.status == RunStatus.COMPLETED
    assert counters.get("count1", 0) == 0
    await service.close()


@pytest.mark.asyncio
async def test_resume_suspended_run_after_approval_decision(tmp_path) -> None:
    """审批挂起后直接 resume：仍停在挂起步骤等待决策，不误跳过。"""
    counters: dict = {}

    async def approve_gate_tool(args: dict) -> dict:
        return {"ok": True}

    service = await _build_service(tmp_path, {"gate": approve_gate_tool})
    yaml_text = """
name: hitl
steps:
  - id: gate
    type: approval
    params: {title: 确认}
  - id: after
    type: tool
    params: {tool: gate}
"""
    record = await service.register_workflow_text(yaml_text)
    run = await service.start_run(record.id)
    assert run.status == RunStatus.SUSPENDED

    again = await service.resume(run.run_id)
    assert again.status == RunStatus.SUSPENDED, "待决审批未处理时 resume 必须保持挂起"
    assert again.current_step == "gate"
    pending = await service.store.get_pending_approval(run.run_id, "gate")
    assert pending is not None
    assert len(await service.list_approvals(run.run_id)) == 1, "不得重复创建审批请求"
    steps = {s.step_id: s for s in await service.list_step_runs(run.run_id)}
    assert steps["gate"].status == StepStatus.WAITING_APPROVAL
    assert "after" not in steps
    await service.close()


@pytest.mark.asyncio
async def test_real_process_kill_resume_from_checkpoint(tmp_path) -> None:
    """真实 kill -9 验收：进程在 s2 执行中被杀，重启后从 s2 继续且 s1 不重跑。"""
    import os
    import signal
    import subprocess
    import sys
    import time

    from workflow_engine.config import load_settings as _load
    from workflow_engine.engine.service import WorkflowService as _Service
    from workflow_engine.store.sqlite import SQLiteStore as _SQLiteStore
    from workflow_engine.trace import TraceWriter as _TraceWriter

    db_path = tmp_path / "kill.db"
    trace_dir = tmp_path / "traces"
    counter_log = tmp_path / "counters.log"
    env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1]))

    proc = subprocess.Popen(
        [sys.executable, "-m", "tests._crash_worker", str(db_path), str(trace_dir),
         str(counter_log)],
        env=env, cwd=str(Path(__file__).resolve().parents[1]),
    )
    try:
        deadline = time.time() + 15
        while time.time() < deadline:
            if counter_log.exists() and "start:s2" in counter_log.read_text(encoding="utf-8"):
                break
            time.sleep(0.05)
        else:
            proc.kill()
            pytest.fail("等待 worker 进入 s2 超时")
        os.kill(proc.pid, signal.SIGKILL)
    finally:
        proc.wait(timeout=10)

    log_after_kill = counter_log.read_text(encoding="utf-8")
    assert "start:s1" in log_after_kill and "end:s1" in log_after_kill
    assert "start:s2" in log_after_kill and "end:s2" not in log_after_kill

    # 重启：全新服务实例读取同一个 SQLite 数据库
    counters: dict = {}

    def make(name: str):
        async def tool(args: dict) -> dict:
            counters[name] = counters.get(name, 0) + 1
            return {"tool": name}
        return tool

    tools = {name: make(name) for name in ("s1", "s2", "s3")}
    settings = _load(env={
        "DATABASE_URL": f"sqlite:///{db_path}",
        "AICODING_TRACE_DIR": str(trace_dir),
    })
    service = _Service(settings=settings, store=_SQLiteStore(str(db_path)),
                       trace_writer=_TraceWriter(trace_dir), tools=tools)
    await service.initialize()

    runs = await service.list_runs()
    assert len(runs) == 1
    run = runs[0]
    assert run.status == RunStatus.RUNNING
    assert run.current_step == "s2"

    resumed = await service.resume(run.run_id)
    assert resumed.status == RunStatus.COMPLETED
    assert counters.get("s1", 0) == 0, "重启恢复后 s1 已完成，绝不重跑"
    assert counters["s2"] == 1 and counters["s3"] == 1
    await service.close()
