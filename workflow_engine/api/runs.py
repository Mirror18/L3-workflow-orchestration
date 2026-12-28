"""运行 API：触发运行、查询详情、导出执行记录与列出运行。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request
from pydantic import ValidationError

from workflow_engine.api.errors import bad_request, not_found
from workflow_engine.api.schemas import StartRunRequest
from workflow_engine.store.base import NotFoundError

router = APIRouter(tags=["runs"])


def _service(request: Request) -> Any:
    return request.app.state.service


@router.post("/v1/workflows/{workflow_id}/runs")
async def start_run(workflow_id: str, request: Request) -> Any:
    """触发工作流运行；请求体可包含 `inputs` 与可选 `trace_id`。"""
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001 - 允许空请求体
        body = {}
    try:
        payload = StartRunRequest.model_validate(body or {})
    except ValidationError as exc:
        return bad_request("请求参数校验失败: " + exc.errors()[0]["msg"])

    service = _service(request)
    trace_id = payload.trace_id or request.headers.get("X-Trace-Id")
    parent_span_id = request.headers.get("X-Parent-Span-Id") or payload.parent_span_id
    try:
        run = await service.start_run(
            workflow_id, inputs=payload.inputs, trace_id=trace_id, parent_span_id=parent_span_id
        )
    except NotFoundError as exc:
        return not_found(str(exc))
    except Exception as exc:  # noqa: BLE001
        return bad_request(str(exc))

    return {
        "run_id": run.run_id,
        "workflow_id": run.workflow_id,
        "status": run.status.value,
        "trace_id": run.trace_id,
        "current_step": run.current_step,
    }


@router.get("/v1/runs")
async def list_runs(request: Request, status: str | None = None,
                    workflow_id: str | None = None) -> Any:
    """列出运行实例（可按状态与工作流过滤）。"""
    service = _service(request)
    runs = await service.list_runs(status=status, workflow_id=workflow_id)
    return {"runs": [run.model_dump(mode="json") for run in runs]}


@router.get("/v1/runs/{run_id}")
async def get_run(run_id: str, request: Request) -> Any:
    """查询运行详情：状态、每步输入输出与当前等待的审批。"""
    service = _service(request)
    try:
        return await service.run_detail(run_id)
    except NotFoundError as exc:
        return not_found(str(exc))


@router.get("/v1/runs/{run_id}/timeline")
async def get_run_timeline(run_id: str, request: Request) -> Any:
    """结构化输出步骤生命周期时间序列（steps / approvals / 有序 events）。"""
    service = _service(request)
    try:
        return await service.timeline(run_id)
    except NotFoundError as exc:
        return not_found(str(exc))


@router.get("/v1/runs/{run_id}/export")
async def export_run(run_id: str, request: Request) -> Any:
    """导出运行全量执行明细（运行 + 步骤 + 审批 + 时间戳）。"""
    service = _service(request)
    try:
        export = await service.export_run(run_id)
    except NotFoundError as exc:
        return not_found(str(exc))
    import os
    if os.environ.get("AICODING_STORAGE_BACKEND", "local").lower() == "service":
        try:
            import sys
            from pathlib import Path as _Path
            _root = str(_Path(__file__).resolve().parents[3])
            if _root not in sys.path: sys.path.insert(0, _root)
            from platform_bridge.storage_client import store_json
            store_json(f"default/{run_id}/workflow/export.json", export)
        except Exception as exc:  # noqa: BLE001
            import logging
            logging.getLogger(__name__).warning(
                "event=degrade component=storage reason=upload_failed fallback=local trace_id=%s error=%s",
                request.headers.get("X-Trace-Id", ""), exc)
    return export


@router.post("/v1/runs/{run_id}/resume")
async def resume_run(run_id: str, request: Request) -> Any:
    """断点续跑指定运行实例。"""
    service = _service(request)
    try:
        run = await service.resume(run_id)
    except NotFoundError as exc:
        return not_found(str(exc))
    except Exception as exc:  # noqa: BLE001
        return bad_request(str(exc))
    return {"run_id": run.run_id, "status": run.status.value,
            "current_step": run.current_step}


@router.post("/v1/runs/{run_id}/cancel")
async def cancel_run(run_id: str, request: Request) -> Any:
    """取消运行实例（状态机校验后置 CANCELLED）。"""
    service = _service(request)
    try:
        run = await service.cancel(run_id)
    except NotFoundError as exc:
        return not_found(str(exc))
    except Exception as exc:  # noqa: BLE001
        return bad_request(str(exc))
    return {"run_id": run.run_id, "status": run.status.value}
