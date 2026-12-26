"""审批 API：POST /v1/runs/{run_id}/approvals/{step_id}。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request

from workflow_engine.api.errors import bad_request, conflict, not_found
from workflow_engine.store.base import ConflictError, NotFoundError

router = APIRouter(tags=["approvals"])


@router.post("/v1/runs/{run_id}/approvals/{step_id}")
async def submit_approval(run_id: str, step_id: str, request: Request) -> Any:
    """提交人工审批决策：`{"decision": "approve"|"reject", "comment": "", "approver": ""}`。"""
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return bad_request("请求体必须是 JSON 对象")
    if not isinstance(body, dict):
        return bad_request("请求体必须是 JSON 对象")

    decision = body.get("decision")
    if decision not in {"approve", "reject"}:
        return bad_request("decision 必须是 approve 或 reject")

    service = request.app.state.service
    try:
        run = await service.submit_approval(
            run_id, step_id, decision,
            comment=body.get("comment"), approver=body.get("approver"),
        )
    except NotFoundError as exc:
        return not_found(str(exc))
    except ConflictError as exc:
        return conflict(str(exc))
    except ValueError as exc:
        return bad_request(str(exc))
    except Exception as exc:  # noqa: BLE001
        return bad_request(str(exc))

    return {
        "run_id": run.run_id,
        "step_id": step_id,
        "decision": decision,
        "status": run.status.value,
        "current_step": run.current_step,
    }
