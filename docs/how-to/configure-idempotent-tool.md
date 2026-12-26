# 如何配置带幂等保护的第三方工具调用

> 目标：让重试/恢复不重复触发外部副作用（下单、支付、发通知）。

---

## 1. 默认行为：`tool` 步骤自带幂等

```yaml
- id: create_order
  type: tool
  params:
    url: "http://tool.internal/orders"
    method: POST
    args:
      sku: "{{ inputs.sku }}"
      qty: "{{ inputs.qty }}"
```

幂等键由引擎自动生成：

```
idem_<run_id>_create_order_<sha256(args)[:12]>
```

- `args` 相同 → 同一个键 → 重复执行时命中缓存，**不再发 HTTP 请求**；
- 可以在输出里看到 `"idempotency_hit": true`。

---

## 2. 用业务唯一键覆盖幂等键（推荐给订单/支付类）

```yaml
- id: create_order
  type: tool
  idempotency_key: "{{ inputs.order_id }}"     # 业务天然唯一键优先
  params:
    url: "http://tool.internal/orders"
    args: {order_id: "{{ inputs.order_id }}", amount: "{{ inputs.amount }}"}
```

为什么推荐：

- 键可读、可排查（Trace 的 `attrs.key` 直接是 `ord_12345`）；
- 同一订单在**不同运行**中重复提交也能被拦截（默认键含 `run_id`，做不到跨运行去重）。

---

## 3. 关闭幂等（纯查询 / 允许重复的副作用）

```yaml
- id: query_price
  type: tool
  params:
    tool: echo
    args: {symbol: "SH600000"}
    idempotent: false        # 不写 idempotency_records
```

---

## 4. 与重试策略配合

```yaml
- id: pay
  type: tool
  idempotency_key: "{{ inputs.payment_id }}"
  params:
    url: "http://tool.internal/pay"
    args: {amount: "{{ inputs.amount }}"}
  retry:
    max_retries: 3
    backoff: exponential
    backoff_seconds: 1
```

行为：

- 第 1 次失败 → 键置 `FAILED`（允许重试）→ 退避后重试 → 成功 → 键置 `COMPLETED`；
- 之后任何重试/恢复命中 `COMPLETED` → 直接复用结果，**不再调用外部**；
- 若下游返回 4xx（不可重试）→ 立即失败，不消耗重试次数。

---

## 5. 自定义本地工具

```python
async def charge(args: dict) -> dict:
    return {"charge_id": f"ch_{args['order_id']}"}

service = WorkflowService(settings)
service.tools["charge"] = charge        # 注入到服务
```

```yaml
- id: charge
  type: tool
  idempotency_key: "{{ inputs.order_id }}"
  params: {tool: charge, args: {order_id: "{{ inputs.order_id }}"}}
```

自定义工具同样默认受幂等保护，除非显式 `idempotent: false`。

---

## 6. 验证方法

```python
from workflow_engine.steps import StepContext, ToolStepExecutor

ctx = StepContext(run_id="run_1", step_id="create_order", spec=step_spec,
                  variables={"inputs": {"order_id": "ord_9"}},
                  settings=settings, trace_writer=trace,
                  idempotency_manager=service.idempotency)
first = await ToolStepExecutor(tools=tools).execute(ctx)
second = await ToolStepExecutor(tools=tools).execute(ctx)
assert second.output["idempotency_hit"] is True
```

参考测试：`tests/test_idempotency.py`、
`tests/test_e2e_integration.py::test_boundary_2_idempotent_tool_calls`。

---

## 7. 已知限制

- 幂等记录无 TTL 清理（`expires_at` 字段已预留）；
- 若崩溃发生在"外部已生效但 `commit` 未落库"之间，键停在 `PENDING`，
  恢复时会被识别为需要重跑/人工介入；
- 幂等作用域为单个 Store（多副本需共用 PostgreSQL）。

原理见 [`../explanation/idempotency.md`](../explanation/idempotency.md)。
