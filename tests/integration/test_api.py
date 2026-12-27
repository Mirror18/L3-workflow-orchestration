"""P5 测试：FastAPI 接口层（状态码、数据契约与异常响应）。"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from workflow_engine.api.app import create_app
from workflow_engine.config import load_settings
from workflow_engine.engine.service import WorkflowService
from tests.conftest import TEST_DB_URL, TEST_SCHEMA, make_test_store
from workflow_engine.trace import TraceWriter


def _build_client(tmp_path) -> TestClient:
    settings = load_settings(env={
        "DATABASE_URL": TEST_DB_URL, "AICODING_L3_DB_SCHEMA": TEST_SCHEMA,
        "AICODING_TRACE_DIR": str(tmp_path / "traces"),
        "AICODING_RETRY_BACKOFF_SECONDS": "0",
    })
    service = WorkflowService(settings=settings,
                              store=make_test_store(),
                              trace_writer=TraceWriter(tmp_path / "traces"))
    app = create_app(settings=settings, service=service)
    return TestClient(app)


SIMPLE_WORKFLOW = {
    "name": "api_simple",
    "version": "1",
    "steps": [
        {"id": "s1", "type": "tool", "params": {"tool": "add", "args": {"a": 1, "b": 2}}},
    ],
}

APPROVAL_WORKFLOW = {
    "name": "api_hitl",
    "steps": [
        {"id": "gate", "type": "approval", "params": {"title": "确认"},
         "reject_target": "deny"},
        {"id": "happy", "type": "tool", "params": {"tool": "echo", "args": {"ok": True}},
         "next": "END"},
        {"id": "deny", "type": "tool", "params": {"tool": "echo", "args": {"ok": False}}},
    ],
}


def test_healthz_returns_200(tmp_path) -> None:
    """/healthz 返回 200 {"status": "ok"}。"""
    with _build_client(tmp_path) as client:
        response = client.get("/healthz")
        assert response.status_code == 200
        body = response.json()
        assert body["status"] == "ok"
        assert body["layer"] == "L3"


def test_register_and_fetch_workflow(tmp_path) -> None:
    """POST /v1/workflows 注册后可通过 GET 查询与列表。"""
    with _build_client(tmp_path) as client:
        response = client.post("/v1/workflows", json=SIMPLE_WORKFLOW)
        assert response.status_code == 200
        workflow_id = response.json()["workflow_id"]

        got = client.get(f"/v1/workflows/{workflow_id}")
        assert got.status_code == 200
        assert got.json()["name"] == "api_simple"
        assert got.json()["spec"]["steps"][0]["id"] == "s1"

        listing = client.get("/v1/workflows")
        assert listing.status_code == 200
        assert len(listing.json()["workflows"]) == 1


def test_register_workflow_yaml_body(tmp_path) -> None:
    """POST /v1/workflows 支持 `{"yaml": "..."}` 文本形式。"""
    yaml_text = """
name: from_yaml
steps:
  - id: s1
    type: tool
    params: {tool: echo}
"""
    with _build_client(tmp_path) as client:
        response = client.post("/v1/workflows", json={"yaml": yaml_text, "id": "wf_yaml"})
        assert response.status_code == 200
        assert response.json()["workflow_id"] == "wf_yaml"


def test_register_invalid_workflow_returns_400(tmp_path) -> None:
    """非法 DSL 注册返回 400 与统一错误结构。"""
    with _build_client(tmp_path) as client:
        response = client.post("/v1/workflows", json={
            "name": "bad",
            "steps": [{"id": "a", "type": "tool", "params": {"tool": "echo"}, "next": "b"},
                      {"id": "b", "type": "tool", "params": {"tool": "echo"},
                       "next": "a"}],
        })
        assert response.status_code == 400
        body = response.json()
        assert "error" in body
        assert body["error"]["code"] == "bad_request"
        assert "循环依赖" in body["error"]["message"]


def test_get_missing_workflow_returns_404(tmp_path) -> None:
    """查询不存在的工作流返回 404。"""
    with _build_client(tmp_path) as client:
        response = client.get("/v1/workflows/wf_missing")
        assert response.status_code == 404
        assert response.json()["error"]["code"] == "not_found"


def test_start_run_and_fetch_detail(tmp_path) -> None:
    """POST /v1/workflows/{id}/runs 触发运行，GET /v1/runs/{id} 返回完整步骤状态与输出。"""
    with _build_client(tmp_path) as client:
        wf_id = client.post("/v1/workflows", json=SIMPLE_WORKFLOW).json()["workflow_id"]
        started = client.post(f"/v1/workflows/{wf_id}/runs", json={"inputs": {}})
        assert started.status_code == 200
        run_id = started.json()["run_id"]
        assert started.json()["status"] == "COMPLETED"

        detail = client.get(f"/v1/runs/{run_id}")
        assert detail.status_code == 200
        body = detail.json()
        assert body["run"]["status"] == "COMPLETED"
        assert len(body["steps"]) == 1
        assert body["steps"][0]["output_json"] == {"sum": 3}
        assert body["steps"][0]["status"] == "COMPLETED"


def test_start_run_with_trace_header(tmp_path) -> None:
    """请求头 X-Trace-Id 被透传到运行实例与 Trace 事件。"""
    with _build_client(tmp_path) as client:
        wf_id = client.post("/v1/workflows", json=SIMPLE_WORKFLOW).json()["workflow_id"]
        response = client.post(
            f"/v1/workflows/{wf_id}/runs", json={},
            headers={"X-Trace-Id": "tr_0123456789abcdef"},
        )
        assert response.status_code == 200
        assert response.json()["trace_id"] == "tr_0123456789abcdef"


def test_start_run_missing_workflow_404(tmp_path) -> None:
    """对不存在的工作流触发运行返回 404。"""
    with _build_client(tmp_path) as client:
        response = client.post("/v1/workflows/wf_missing/runs", json={})
        assert response.status_code == 404


def test_get_missing_run_404_and_export(tmp_path) -> None:
    """查询/导出不存在的运行返回 404；正常导出包含步骤与审批。"""
    with _build_client(tmp_path) as client:
        assert client.get("/v1/runs/run_missing").status_code == 404
        assert client.get("/v1/runs/run_missing/export").status_code == 404

        wf_id = client.post("/v1/workflows", json=SIMPLE_WORKFLOW).json()["workflow_id"]
        run_id = client.post(f"/v1/workflows/{wf_id}/runs", json={}).json()["run_id"]
        exported = client.get(f"/v1/runs/{run_id}/export")
        assert exported.status_code == 200
        body = exported.json()
        assert body["run_id"] == run_id
        assert "exported_at" in body
        assert len(body["steps"]) == 1


def test_approval_flow_via_api(tmp_path) -> None:
    """审批步骤挂起 → POST approvals approve → 运行完成。"""
    with _build_client(tmp_path) as client:
        wf_id = client.post("/v1/workflows", json=APPROVAL_WORKFLOW).json()["workflow_id"]
        started = client.post(f"/v1/workflows/{wf_id}/runs", json={}).json()
        assert started["status"] == "SUSPENDED"
        run_id = started["run_id"]

        detail = client.get(f"/v1/runs/{run_id}").json()
        assert len(detail["pending_approvals"]) == 1
        assert detail["pending_approvals"][0]["step_id"] == "gate"

        decision = client.post(f"/v1/runs/{run_id}/approvals/gate",
                               json={"decision": "approve", "comment": "ok",
                                     "approver": "alice"})
        assert decision.status_code == 200
        assert decision.json()["status"] == "COMPLETED"

        final = client.get(f"/v1/runs/{run_id}").json()
        step_ids = {s["step_id"] for s in final["steps"]}
        assert "happy" in step_ids and "deny" not in step_ids


def test_approval_reject_via_api(tmp_path) -> None:
    """POST approvals reject → 走拒绝分支。"""
    with _build_client(tmp_path) as client:
        wf_id = client.post("/v1/workflows", json=APPROVAL_WORKFLOW).json()["workflow_id"]
        run_id = client.post(f"/v1/workflows/{wf_id}/runs", json={}).json()["run_id"]
        response = client.post(f"/v1/runs/{run_id}/approvals/gate",
                               json={"decision": "reject", "comment": "不行"})
        assert response.status_code == 200
        assert response.json()["status"] == "COMPLETED"
        final = client.get(f"/v1/runs/{run_id}").json()
        assert any(s["step_id"] == "deny" for s in final["steps"])


def test_approval_error_status_codes(tmp_path) -> None:
    """审批接口异常：非法决策 400、未找到 404、非挂起状态 409。"""
    with _build_client(tmp_path) as client:
        wf_id = client.post("/v1/workflows", json=APPROVAL_WORKFLOW).json()["workflow_id"]
        run_id = client.post(f"/v1/workflows/{wf_id}/runs", json={}).json()["run_id"]

        assert client.post(f"/v1/runs/{run_id}/approvals/gate",
                           json={"decision": "maybe"}).status_code == 400
        assert client.post(f"/v1/runs/{run_id}/approvals/nope",
                           json={"decision": "approve"}).status_code == 404

        client.post(f"/v1/runs/{run_id}/approvals/gate", json={"decision": "approve"})
        conflict = client.post(f"/v1/runs/{run_id}/approvals/gate",
                               json={"decision": "approve"})
        assert conflict.status_code == 409
        assert conflict.json()["error"]["code"] == "conflict"


def test_list_runs_filtering(tmp_path) -> None:
    """GET /v1/runs 支持按状态与工作流过滤。"""
    with _build_client(tmp_path) as client:
        wf_id = client.post("/v1/workflows", json=SIMPLE_WORKFLOW).json()["workflow_id"]
        client.post(f"/v1/workflows/{wf_id}/runs", json={})
        all_runs = client.get("/v1/runs").json()["runs"]
        assert len(all_runs) == 1
        completed = client.get("/v1/runs?status=COMPLETED").json()["runs"]
        assert len(completed) == 1
        failed = client.get("/v1/runs?status=FAILED").json()["runs"]
        assert len(failed) == 0
        by_wf = client.get(f"/v1/runs?workflow_id={wf_id}").json()["runs"]
        assert len(by_wf) == 1


def test_schedules_api_crud(tmp_path) -> None:
    """POST/GET /v1/schedules 注册、列表、暂停、激活与手动触发。"""
    with _build_client(tmp_path) as client:
        wf_id = client.post("/v1/workflows", json=SIMPLE_WORKFLOW).json()["workflow_id"]

        created = client.post("/v1/schedules", json={
            "workflow_id": wf_id, "cron_expr": "*/5 * * * *", "inputs": {"k": "v"},
        })
        assert created.status_code == 200
        schedule_id = created.json()["schedule_id"]
        assert created.json()["next_run_at"] is not None

        listing = client.get("/v1/schedules")
        assert len(listing.json()["schedules"]) == 1

        paused = client.post(f"/v1/schedules/{schedule_id}/pause")
        assert paused.status_code == 200 and paused.json()["is_active"] is False
        assert len(client.get("/v1/schedules?active_only=true").json()["schedules"]) == 0

        activated = client.post(f"/v1/schedules/{schedule_id}/activate")
        assert activated.json()["is_active"] is True

        fired = client.post(f"/v1/schedules/{schedule_id}/fire")
        assert fired.status_code == 200
        assert fired.json()["run_id"] is not None
        assert fired.json()["next_run_at"] is not None


def test_schedule_invalid_cron_and_missing_workflow(tmp_path) -> None:
    """非法 cron 400、工作流不存在 404。"""
    with _build_client(tmp_path) as client:
        wf_id = client.post("/v1/workflows", json=SIMPLE_WORKFLOW).json()["workflow_id"]
        bad = client.post("/v1/schedules", json={
            "workflow_id": wf_id, "cron_expr": "not-a-cron"})
        assert bad.status_code == 400
        missing = client.post("/v1/schedules", json={
            "workflow_id": "wf_missing", "cron_expr": "*/5 * * * *"})
        assert missing.status_code == 404
        missing_field = client.post("/v1/schedules", json={"workflow_id": wf_id})
        assert missing_field.status_code == 400


def test_resume_endpoint(tmp_path) -> None:
    """POST /v1/runs/{id}/resume 可恢复挂起/失败的运行。"""
    with _build_client(tmp_path) as client:
        wf_id = client.post("/v1/workflows", json=APPROVAL_WORKFLOW).json()["workflow_id"]
        run_id = client.post(f"/v1/workflows/{wf_id}/runs", json={}).json()["run_id"]
        resumed = client.post(f"/v1/runs/{run_id}/resume")
        assert resumed.status_code == 200
        assert resumed.json()["status"] == "SUSPENDED"

def test_parent_span_header_and_cancel(tmp_path) -> None:
    with _build_client(tmp_path) as client:
        wf = client.post("/v1/workflows", json=SIMPLE_WORKFLOW).json()["workflow_id"]
        resp = client.post(
            f"/v1/workflows/{wf}/runs",
            json={"inputs": {}, "trace_id": "tr_0123456789abcdef"},
            headers={"X-Parent-Span-Id": "sp_caller"},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "COMPLETED"
        run_id = body["run_id"]
        detail = client.get(f"/v1/runs/{run_id}").json()
        run = detail["run"]
        assert run["context"]["_trace_parent_id"] == "sp_caller"
        events = TraceWriter(tmp_path / "traces").read_events("tr_0123456789abcdef")
        run_ev = next(e for e in events if e["kind"] == "workflow_run")
        step_ev = next(e for e in events if e["kind"] == "workflow_step")
        assert run_ev["parent_id"] == "sp_caller"
        assert step_ev["parent_id"] == run_ev["span_id"]
        # 已完成运行取消返回 400
        assert client.post(f"/v1/runs/{run_id}/cancel").status_code == 400


def test_timeline_endpoint_returns_steps_and_approvals(tmp_path) -> None:
    """GET /v1/runs/{id}/timeline 返回步骤生命周期与审批时间序列。"""
    with _build_client(tmp_path) as client:
        wf = client.post("/v1/workflows", json=APPROVAL_WORKFLOW).json()["workflow_id"]
        run_id = client.post(f"/v1/workflows/{wf}/runs", json={"inputs": {}}).json()["run_id"]
        assert client.get(f"/v1/runs/{run_id}/timeline").json()["status"] == "SUSPENDED"
        client.post(
            f"/v1/runs/{run_id}/approvals/gate",
            json={"decision": "approve", "comment": "ok", "approver": "tester"},
        )
        resp = client.get(f"/v1/runs/{run_id}/timeline")
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["status"] == "COMPLETED"
        assert [s["step_id"] for s in data["steps"]][0] == "gate"
        assert all("duration_ms" in s and "status" in s for s in data["steps"])
        gate = next(s for s in data["steps"] if s["step_id"] == "gate")
        assert gate["status"] == "COMPLETED" and gate["duration_ms"] is not None
        approval = data["approvals"][0]
        assert approval["decision"] == "approve" and approval["comment"] == "ok"
        assert approval["wait_ms"] is not None
        assert [e["kind"] for e in data["events"]].count("step") >= 2
        assert any(e["kind"] == "approval" for e in data["events"])
        assert client.get("/v1/runs/run_missing/timeline").status_code == 404
