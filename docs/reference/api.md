# HTTP REST API 契约参考

> 实现：`workflow_engine/api/`。默认地址 `http://127.0.0.1:8300`。
> 错误响应统一结构：`{"error": {"message": str, "type": str, "code": str}}`。

---

## 通用约定

- **请求**：`Content-Type: application/json`
- **追踪**：请求头 `X-Trace-Id`（本层生成时为 `tr_<16hex>`；上游传入的合法 `tr_*` 原样透传）贯穿运行与全部 Trace 事件；缺失时由入口生成；请求头 `X-Parent-Span-Id`（或请求体 `parent_span_id`）作为本层根事件父 span，并向步骤下游继续传递
- **错误码**：`bad_request`(400)、`not_found`(404)、`conflict`(409)、`internal_error`(500)
- **时间**：所有时间戳为 UTC ISO 8601 `YYYY-MM-DDTHH:MM:SSZ`

---

## 1. 健康检查

### `GET /healthz`

```json
{
  "status": "ok",
  "layer": "L3",
  "database": "postgresql",
  "trace_dir": "./traces"
}
```

---

## 2. 工作流定义

### `POST /v1/workflows`

注册或更新工作流定义。支持两种请求体：

**(a) 完整 DSL JSON**（字段见 `workflow-spec.md`）

```json
{
  "name": "simple",
  "version": "1",
  "steps": [
    {"id": "s1", "type": "tool", "params": {"tool": "add", "args": {"a": 1, "b": 2}}}
  ]
}
```

**(b) YAML 文本**

```json
{"yaml": "name: simple\nsteps:\n  - {id: s1, type: tool, params: {tool: echo}}\n", "id": "wf_fixed"}
```

**200 响应**

```json
{"workflow_id": "wf_a1b2c3d4", "name": "simple", "version": "1"}
```

**400**：DSL 语法错误、结构校验失败、循环依赖（`message` 含行号或错误原因）

---

### `GET /v1/workflows`

**200 响应**

```json
{"workflows": [
  {"workflow_id": "wf_a1b2c3d4", "name": "simple", "version": "1",
   "created_at": "2026-12-27T00:00:00Z", "updated_at": "2026-12-27T00:00:00Z"}
]}
```

### `GET /v1/workflows/{workflow_id}`

**200**：`{"workflow_id", "name", "version", "spec", "created_at", "updated_at"}`
**404**：工作流不存在

---

## 3. 运行

### `POST /v1/workflows/{workflow_id}/runs`

**请求体**（可省略）

```json
{"inputs": {"order_id": "A1"}, "trace_id": "tr_0123456789abcdef"}
```

**200 响应**（同步执行到终态或挂起后返回）

```json
{
  "run_id": "run_3f9a1c2b7d4e5a01",
  "workflow_id": "wf_a1b2c3d4",
  "status": "COMPLETED",
  "trace_id": "tr_0123456789abcdef",
  "current_step": null
}
```

`status` 取值：`PENDING | RUNNING | SUSPENDED | COMPLETED | FAILED | CANCELLED`。
`SUSPENDED` 表示停在审批步骤，需调用审批接口。

**404**：工作流不存在

---

### `GET /v1/runs`

查询参数：`status`（可选）、`workflow_id`（可选）

**200**：`{"runs": [WorkflowRun, ...]}`

### `GET /v1/runs/{run_id}`

**200 响应**（运行详情：状态、每步输入输出、当前等待的审批）

```json
{
  "run": {
    "run_id": "run_…", "workflow_id": "wf_…", "status": "SUSPENDED",
    "context": {"inputs": {...}, "steps": {"s1": {"output": {...}, "status": "COMPLETED"}}},
    "current_step": "gate", "error": null, "trace_id": "tr_…",
    "created_at": "...", "started_at": "...", "finished_at": null, "spec_json": {...}
  },
  "steps": [
    {"step_run_id": "sr_…", "run_id": "run_…", "step_id": "s1", "step_type": "tool",
     "status": "COMPLETED", "attempt": 0, "input_json": {}, "output_json": {"sum": 3},
     "error": null, "next_step": "gate", "started_at": "...", "finished_at": "..."}
  ],
  "approvals": [{"approval_id": "ap_…", "step_id": "gate", "decision": null, ...}],
  "pending_approvals": [{"approval_id": "ap_…", "step_id": "gate", "title": "确认", ...}]
}
```

**404**：运行不存在

### `GET /v1/runs/{run_id}/timeline`

**200**：结构化步骤生命周期时间序列：
`{run_id, workflow_id, workflow_name, status, trace_id, started_at, finished_at, duration_ms,
steps:[{step_run_id, step_id, step_type, attempt, status, started_at, finished_at, duration_ms, error, output}],
approvals:[{approval_id, step_id, decision, comment, approver, created_at, resolved_at, wait_ms}],
events:[{ts, kind, step_id, status, label}]}`；未知 run_id 返回 404。

### `GET /v1/runs/{run_id}/export`

**200**：`{"exported_at": "...", "run_id": "...", "run": {...}, "steps": [...], "approvals": [...], "pending_approvals": [...]}`

### `POST /v1/runs/{run_id}/resume`

断点续跑（跳过已完成步骤）。**200**：`{"run_id", "status", "current_step"}`
**404**：运行不存在；**400**：状态不允许恢复（如已取消）

### `POST /v1/runs/{run_id}/cancel`

取消运行（状态机校验后置 `CANCELLED`）。**200**：`{"run_id", "status": "CANCELLED"}`
**404**：运行不存在；**400**：状态不允许取消（如已终态）

---

## 4. 审批（HITL）

### `POST /v1/runs/{run_id}/approvals/{step_id}`

**请求体**

```json
{"decision": "approve", "comment": "同意发布", "approver": "alice"}
```

`decision` 仅接受 `approve` / `reject`。

**200 响应**

```json
{"run_id": "run_…", "step_id": "gate", "decision": "approve",
 "status": "COMPLETED", "current_step": null}
```

行为：

- `approve`：该步骤置 `COMPLETED`，按 `next`/顺序继续执行；
- `reject`：该步骤置 `REJECTED`，跳 `reject_target`；未配置则运行 `FAILED`；
- 提交后引擎自动唤醒（`resume`）继续推进。

**状态码**：`400` 非法决策 / 请求体非对象；`404` 运行不存在或该步无待决审批；
`409` 运行不处于 `SUSPENDED`（如已处理过的重复提交）

---

## 5. 定时调度

### `POST /v1/schedules`

```json
{"workflow_id": "wf_a1b2c3d4", "cron_expr": "*/5 * * * *",
 "inputs": {"k": "v"}, "schedule_id": "sch_custom", "is_active": true}
```

**200 响应**：`ScheduleRecord`（含 `next_run_at`）
**400**：cron 表达式非法或缺少必填字段；**404**：工作流不存在

### `GET /v1/schedules?active_only=true`

**200**：`{"schedules": [ScheduleRecord, ...]}`

### `GET /v1/schedules/{schedule_id}`

**200**：`ScheduleRecord`；**404**：不存在

### `POST /v1/schedules/{schedule_id}/activate` / `.../pause`

**200**：更新后的 `ScheduleRecord`；**404**：不存在

### `POST /v1/schedules/{schedule_id}/fire`

立即手动触发一次（运维/验证用）。

**200**：`{"schedule_id", "workflow_id", "triggered_at", "run_id", "status", "next_run_at"}`

---

## 调度记录结构（ScheduleRecord）

```json
{
  "schedule_id": "sch_…", "workflow_id": "wf_…", "cron_expr": "*/5 * * * *",
  "is_active": true, "input_json": {"k": "v"},
  "last_run_at": null, "next_run_at": "2026-12-27T00:05:00Z",
  "created_at": "2026-12-27T00:00:00Z"
}
```
