"""工作流定义 API：POST /v1/workflows、GET /v1/workflows、GET /v1/workflows/{id}。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request
from pydantic import ValidationError

from workflow_engine.api.errors import bad_request, not_found
from workflow_engine.api.schemas import CreateWorkflowRequest
from workflow_engine.parser.yaml_parser import WorkflowParseError

router = APIRouter(prefix="/v1/workflows", tags=["workflows"])


def _service(request: Request) -> Any:
    return request.app.state.service


@router.post("")
async def create_workflow(request: Request) -> Any:
    """注册工作流定义（请求体支持完整 DSL JSON 或 `{"yaml": "..."}` 文本）。"""
    try:
        payload = CreateWorkflowRequest.model_validate(await request.json())
    except Exception as exc:  # noqa: BLE001
        return bad_request("请求参数校验失败: " + (exc.errors()[0]["msg"] if hasattr(exc, "errors") else "请求体必须是 JSON 对象"))
    body = payload.model_dump(by_alias=True, exclude_none=True)
    service = _service(request)

    if payload.yaml_text is not None:
        try:
            record = await service.register_workflow_text(
                payload.yaml_text, workflow_id=body.get("id")
            )
        except WorkflowParseError as exc:
            return bad_request(str(exc))
        return {"workflow_id": record.id, "name": record.name, "version": record.version}

    from workflow_engine.parser.yaml_parser import parse_workflow_dict

    spec = body.get("spec") if body.get("spec") is not None else body
    try:
        parsed = parse_workflow_dict(spec)
    except WorkflowParseError as exc:
        return bad_request(str(exc))
    try:
        record = await service.register_workflow(parsed)
    except Exception as exc:  # noqa: BLE001 - 注册失败统一 400
        return bad_request(str(exc))
    return {"workflow_id": record.id, "name": record.name, "version": record.version}


@router.get("")
async def list_workflows(request: Request) -> Any:
    """列出全部工作流定义。"""
    service = _service(request)
    records = await service.list_workflows()
    return {
        "workflows": [
            {"workflow_id": r.id, "name": r.name, "version": r.version,
             "created_at": r.created_at, "updated_at": r.updated_at}
            for r in records
        ]
    }


@router.get("/{workflow_id}")
async def get_workflow(workflow_id: str, request: Request) -> Any:
    """查询单个工作流定义（含 DSL 全文）。"""
    service = _service(request)
    record = await service.get_workflow(workflow_id)
    if record is None:
        return not_found(f"工作流不存在: {workflow_id}")
    return {
        "workflow_id": record.id,
        "name": record.name,
        "version": record.version,
        "spec": record.spec_json,
        "created_at": record.created_at,
        "updated_at": record.updated_at,
    }
