"""P4 测试：并行步骤（多分支并发调度、结果汇聚与异常处理）。"""

from __future__ import annotations

import asyncio
import time

import pytest

from workflow_engine.config import load_settings
from workflow_engine.engine.service import WorkflowService
from workflow_engine.models.execution import RunStatus, StepStatus
from workflow_engine.models.workflow import BranchSpec, StepSpec, StepType
from workflow_engine.parser.yaml_parser import parse_workflow_text
from workflow_engine.steps import ParallelStepExecutor, StepContext, StepExecutionError
from tests.conftest import TEST_DB_URL, TEST_SCHEMA, make_test_store
from workflow_engine.trace import TraceWriter

PARALLEL_YAML = """
name: parallel_research
steps:
  - id: research
    type: parallel
    branches:
      - id: b_web
        steps:
          - id: web_search
            type: tool
            params: {tool: search, args: {q: "web"}}
      - id: b_docs
        steps:
          - id: doc_search
            type: tool
            params: {tool: search, args: {q: "docs"}}
      - id: b_news
        steps:
          - id: news_search
            type: tool
            params: {tool: search, args: {q: "news"}}
  - id: summarize
    type: tool
    params:
      tool: merge
      args:
        count: "{{ steps.research.output.branch_count }}"
"""


async def _build_service(tmp_path, tools: dict) -> WorkflowService:
    settings = load_settings(env={
        "DATABASE_URL": TEST_DB_URL, "AICODING_L3_DB_SCHEMA": TEST_SCHEMA,
        "AICODING_TRACE_DIR": str(tmp_path / "traces"),
        "AICODING_RETRY_BACKOFF_SECONDS": "0",
    })
    service = WorkflowService(settings=settings,
                              store=make_test_store(),
                              trace_writer=TraceWriter(tmp_path / "traces"),
                              tools=tools)
    await service.initialize()
    return service


@pytest.mark.asyncio
async def test_parallel_branches_run_concurrently(tmp_path) -> None:
    """多分支并发执行：总耗时显著小于串行耗时之和。"""
    timestamps: dict[str, float] = {}
    active = {"now": 0, "max": 0}

    async def search(args: dict) -> dict:
        key = args["q"]
        active["now"] += 1
        active["max"] = max(active["max"], active["now"])
        timestamps[key] = time.perf_counter()
        await asyncio.sleep(0.1)
        active["now"] -= 1
        return {"query": key, "hits": 3}

    async def merge(args: dict) -> dict:
        return {"merged_count": args.get("count")}

    service = await _build_service(tmp_path, {"search": search, "merge": merge})
    record = await service.register_workflow_text(PARALLEL_YAML)
    started = time.perf_counter()
    run = await service.start_run(record.id)
    elapsed = time.perf_counter() - started

    assert run.status == RunStatus.COMPLETED
    assert active["max"] == 3, "三个分支应同时在执行（并发度 3）"
    assert elapsed < 0.28, f"并发执行耗时应远小于串行 0.3s（实际 {elapsed:.3f}s）"

    # 汇聚结果
    research = run.context["steps"]["research"]["output"]
    assert research["branch_count"] == 3
    assert set(research["branches"]) == {"b_web", "b_docs", "b_news"}
    assert all(info["status"] == "completed"
               for info in research["branches"].values())
    assert research["merged"]["b_web.web_search"]["hits"] == 3
    assert run.context["steps"]["summarize"]["output"]["merged_count"] == 3
    await service.close()


@pytest.mark.asyncio
async def test_parallel_branch_failure_fails_workflow(tmp_path) -> None:
    """任一分支失败导致并行步骤失败，工作流标记 FAILED。"""
    async def search(args: dict) -> dict:
        if args["q"] == "docs":
            raise RuntimeError("文档检索服务不可用")
        return {"query": args["q"]}

    service = await _build_service(tmp_path, {"search": search})
    record = await service.register_workflow_text("""
name: parallel_fail
steps:
  - id: research
    type: parallel
    branches:
      - id: b_web
        steps:
          - id: web_search
            type: tool
            params: {tool: search, args: {q: "web"}}
      - id: b_docs
        steps:
          - id: doc_search
            type: tool
            params: {tool: search, args: {q: "docs"}}
""")
    run = await service.start_run(record.id)
    assert run.status == RunStatus.FAILED
    assert run.error and "b_docs" in run.error

    steps = {s.step_id: s for s in await service.list_step_runs(run.run_id)}
    assert steps["research"].status == StepStatus.FAILED
    assert steps["b_web.web_search"].status == StepStatus.COMPLETED
    assert steps["b_docs.doc_search"].status == StepStatus.FAILED
    await service.close()


@pytest.mark.asyncio
async def test_parallel_branch_steps_persisted_individually(tmp_path) -> None:
    """分支内步骤各自落库为步骤记录（含分支前缀 step_id）。"""
    async def search(args: dict) -> dict:
        return {"query": args["q"]}

    service = await _build_service(tmp_path, {"search": search})
    record = await service.register_workflow_text(PARALLEL_YAML)
    run = await service.start_run(record.id)
    step_ids = {s.step_id for s in await service.list_step_runs(run.run_id)}
    assert {"research", "b_web.web_search", "b_docs.doc_search",
            "b_news.news_search", "summarize"} <= step_ids
    await service.close()


@pytest.mark.asyncio
async def test_parallel_without_branch_runner_non_retryable(tmp_path) -> None:
    """缺少 branch_runner 时并行步骤抛不可重试错误。"""
    from workflow_engine.idempotency.manager import IdempotencyManager

    store = make_test_store()
    await store.initialize()
    spec = parse_workflow_text(PARALLEL_YAML)
    parallel_step = spec.step_map()["research"]
    context = StepContext(
        run_id="run_1", step_id="research", spec=parallel_step,
        settings=load_settings(env={"DATABASE_URL": TEST_DB_URL, "AICODING_L3_DB_SCHEMA": TEST_SCHEMA,
                                    "AICODING_TRACE_DIR": str(tmp_path / "traces")}),
        trace_writer=TraceWriter(tmp_path / "traces"),
        idempotency_manager=IdempotencyManager(store),
    )
    with pytest.raises(StepExecutionError) as exc:
        await ParallelStepExecutor().execute(context)
    assert exc.value.retryable is False
    await store.close()


@pytest.mark.asyncio
async def test_parallel_single_branch(tmp_path) -> None:
    """单分支并行步骤正常工作。"""
    async def search(args: dict) -> dict:
        return {"query": args["q"]}

    service = await _build_service(tmp_path, {"search": search})
    record = await service.register_workflow_text("""
name: parallel_single
steps:
  - id: solo
    type: parallel
    branches:
      - id: only
        steps:
          - id: s
            type: tool
            params: {tool: search, args: {q: "solo"}}
""")
    run = await service.start_run(record.id)
    assert run.status == RunStatus.COMPLETED
    assert run.context["steps"]["solo"]["output"]["branch_count"] == 1
    await service.close()


@pytest.mark.asyncio
async def test_parallel_multi_step_branch_sequential_within_branch(tmp_path) -> None:
    """分支内多步骤按声明顺序串行执行。"""
    order: list[str] = []

    async def step_a(args: dict) -> dict:
        order.append("a")
        return {"a": 1}

    async def step_b(args: dict) -> dict:
        order.append("b")
        return {"b": 2}

    service = await _build_service(tmp_path, {"a": step_a, "b": step_b})
    record = await service.register_workflow_text("""
name: parallel_multi_step
steps:
  - id: fanout
    type: parallel
    branches:
      - id: branch1
        steps:
          - id: first
            type: tool
            params: {tool: a}
          - id: second
            type: tool
            params: {tool: b}
""")
    run = await service.start_run(record.id)
    assert run.status == RunStatus.COMPLETED
    assert order == ["a", "b"]
    output = run.context["steps"]["fanout"]["output"]
    assert set(output["merged"]) == {"branch1.first", "branch1.second"}
    await service.close()


def test_parallel_spec_requires_branches() -> None:
    """解析层校验 parallel 必须有 branches。"""
    from workflow_engine.parser.yaml_parser import WorkflowParseError

    with pytest.raises(WorkflowParseError, match="缺少 branches"):
        parse_workflow_text("""
name: bad_parallel
steps:
  - id: p
    type: parallel
""")
