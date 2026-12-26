# 如何定义一个包含人工审批（HITL）的工作流

> 目标：让工作流在关键步骤暂停，等待人工 `approve` / `reject`，并驱动后续分支。

---

## 1. 最小可用的审批步骤

```yaml
name: my_approval_flow
steps:
  - id: prepare
    type: tool
    params: {tool: echo, args: {version: "{{ inputs.version }}"}}

  - id: review_gate              # 审批步骤
    type: approval
    reject_target: rollback      # reject 时跳到这个步骤
    params:
      title: "发布审批：{{ inputs.version }}"
      prompt: "变更内容是 {{ steps.prepare.output.echo.version }}，是否允许发布?"
      payload:                   # 可选，随审批请求存档
        version: "{{ inputs.version }}"

  - id: deploy
    type: tool
    next: END                    # approve 后执行到这里即结束
    params: {tool: echo, args: {action: deploy}}

  - id: rollback
    type: tool
    params: {tool: echo, args: {action: rollback}}
```

要点：

- `type: approval` 是唯一的挂起触发点；
- `reject_target` **可选**：不配置时 reject 直接令运行 `FAILED`（`error` 说明原因）；
- `approve` 后的去向：步骤的 `next`，否则按 `steps` 声明顺序推进
  （上面例子中 approve 后顺序执行到 `deploy`，而 `deploy` 需显式 `next: END`，
  否则会继续顺序执行到 `rollback`）；
- `params.title/prompt/payload` 都支持 `{{ 模板 }}`。

---

## 2. 运行与提交审批

```bash
# 触发运行（会停在 SUSPENDED）
wf run my_approval_flow.yaml --input '{"version":"v1"}'
# → status: SUSPENDED  current_step: review_gate
```

### 方式 A：CLI

```bash
wf approve <run_id> review_gate --decision approve --comment "同意" --approver alice
wf approve <run_id> review_gate --decision reject  --comment "风险过高"
```

### 方式 B：REST API

```bash
curl -X POST http://127.0.0.1:8300/v1/runs/<run_id>/approvals/review_gate \
  -H 'Content-Type: application/json' \
  -d '{"decision":"approve","comment":"同意","approver":"alice"}'
```

提交后引擎自动唤醒（内部走 `resume`）继续推进，响应中直接返回最新状态。

---

## 3. 查询待决审批

`GET /v1/runs/{run_id}` 返回 `pending_approvals` 数组：

```json
{
  "pending_approvals": [{
    "approval_id": "ap_…", "run_id": "run_…", "step_id": "review_gate",
    "title": "发布审批：v1", "prompt": "…", "payload": {"version": "v1"},
    "decision": null, "created_at": "2026-12-27T00:00:00Z", "resolved_at": null
  }]
}
```

---

## 4. 常见问题

| 现象 | 原因 | 处理 |
|---|---|---|
| 提交审批返回 `409 conflict` | 运行不在 `SUSPENDED`（已处理/已结束） | 先 `GET /v1/runs/{id}` 看状态 |
| 提交审批返回 `404 not_found` | step_id 不是审批步骤，或审批已处理 | 用 `pending_approvals` 里的 `step_id` |
| reject 后运行 `FAILED` | 未配置 `reject_target` | 加上 `reject_target: <步骤 id>` |
| 挂了很久 `wf resume` 还是 `SUSPENDED` | 审批仍待决，恢复不会绕过审批 | 提交决策；引擎不会重复创建审批请求 |

---

## 5. 完整示例

见 [`examples/workflows/hitl_approval.yaml`](../../examples/workflows/hitl_approval.yaml)，
测试见 `tests/test_approval.py` 与 `tests/test_e2e_integration.py::test_boundary_4_*`。
