"""审批 API：POST /v1/runs/{run_id}/approvals/{step_id}。"""

from __future__ import annotations

import os as _os, sys as _sys
from pathlib import Path as _Path
_root = str(_Path(__file__).resolve().parents[3])
if _root not in _sys.path: _sys.path.insert(0, _root)
from platform_bridge.audit_client import from_request as _audit_from_request

from typing import Any

from fastapi import APIRouter, Request
from pydantic import ValidationError

from workflow_engine.api.errors import bad_request, conflict, not_found
from workflow_engine.api.schemas import ApprovalRequest
from workflow_engine.store.base import ConflictError, NotFoundError

router = APIRouter(tags=["approvals"])


@router.post("/v1/runs/{run_id}/approvals/{step_id}")
async def submit_approval(run_id: str, step_id: str, request: Request) -> Any:
    """提交人工审批决策：`{"decision": "approve"|"reject", "comment": "", "approver": ""}`。"""
    try:
        payload = ApprovalRequest.model_validate(await request.json())
    except Exception as exc:  # noqa: BLE001
        return bad_request("请求参数校验失败: " + (exc.errors()[0]["msg"] if hasattr(exc, "errors") else "请求体必须是 JSON 对象"))

    decision = payload.decision

    service = request.app.state.service
    try:
        run = await service.submit_approval(
            run_id, step_id, decision,
            comment=payload.comment, approver=payload.approver,
        )
    except NotFoundError as exc:
        return not_found(str(exc))
    except ConflictError as exc:
        return conflict(str(exc))
    except ValueError as exc:
        return bad_request(str(exc))
    except Exception as exc:  # noqa: BLE001
        return bad_request(str(exc))

    _audit_from_request(request, "l3.approval.submit", resource=f"{run_id}/{step_id}", detail={"decision": decision})
    return {
        "run_id": run.run_id,
        "step_id": step_id,
        "decision": decision,
        "status": run.status.value,
        "current_step": run.current_step,
    }
