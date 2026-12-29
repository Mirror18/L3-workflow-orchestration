# 幂等性设计与副作用防护模型

> 对应实现：`workflow_engine/idempotency/manager.py`、`workflow_engine/steps/tool_step.py`、
> 存储表 `idempotency_records`。本文解释「为什么不能裸跑工具」以及幂等键的生命周期。

---

## 1. 问题：重试与恢复必然带来重复调用

Durable 引擎的两个核心能力天然会重复触发副作用：

- **重试**：某步骤失败（超时/5xx）后按 `RetryPolicy` 再试；
- **恢复**：崩溃后孤儿步骤被重新执行（引擎无法判断外部是否已完成）。

若工具是"创建订单""发起支付""发送通知"这类非幂等操作，重复调用意味着**重复下单/重复扣费**。
幂等层的职责：把"是否执行过"从"猜测"变成"查记录"。

> 设计原则：**副作用只发生一次，结果可被无限次复用**。

---

## 2. 幂等键生成规则

实现：`IdempotencyManager.make_key`

```
默认：idem_<run_id>_<step_id>_<sha256(params)[:12]>
显式：step.idempotency_key 模板，如 "{{ inputs.order_id }}"
```

| 组成 | 为什么 | 例子 |
|---|---|---|
| `run_id` | 跨运行隔离：两次运行相同参数是两次真实业务动作 | `run_3f9a…` |
| `step_id` | 同一运行内不同步骤可调用同一工具而互不干扰 | `create_order` |
| 参数摘要 | 同一步骤参数变化 = 新的业务动作（如重试时换了 SKU） | `sha256 …12位` |
| （可选）显式模板 | 业务天然唯一键（订单号/幂等 ID）优先于哈希 | `ord_12345` |

**为什么默认使用"run_id + step_id + 参数摘要"三者**：

- 只用 `run_id+step_id`：参数变了也命中旧缓存 → 结果错；
- 只用参数摘要：两个不同运行做同样操作（如"每天 08:00 发日报"）会互相串扰；
- 三者组合：既隔离业务实例，又对参数敏感。

**为什么重试/恢复共用同一个键**：重试与恢复都是"同一 run 的同一 step 的同一参数"，
必须命中同一键才能实现"副作用只发生一次"。因此键里**不含 attempt**（这一点与
`ARCHITECTURE.md` §3.3 中"包含 attempt"的举例不同，是经过权衡后的修正：
含 attempt 会让重试产生新的键，直接破坏幂等——详见 §7）。

---

## 3. 键状态机与生命周期

```
   acquire(key)
        │
        ▼
   ┌──────────┐   commit(output)   ┌───────────┐
   │ PENDING  │───────────────────►│ COMPLETED │  ← 命中后直接复用 output_json
   └────┬─────┘                    └───────────┘
        │ fail(error)
        ▼
   ┌──────────┐  acquire(key) 重新抢占
   │  FAILED  │──────────────────────────► PENDING
   └──────────┘
```

实现语义（`WorkflowStore.acquire_idempotency` 的三分支）：

| 已有记录 | `acquire` 行为 | 调用方动作 |
|---|---|---|
| 无 | 插入 `PENDING`，返回 `None` | **执行**副作用 |
| `COMPLETED` | 返回该记录 | **不执行**，直接返回 `output_json` |
| `PENDING` | 抛 `ConflictError` | 并发执行中，拒绝重复抢占 |
| `FAILED` | 允许重新抢占（重置为 `PENDING`） | 重试执行 |

**为什么 `FAILED` 可重入**：失败意味着"副作用未确认发生"，重试是恢复正确性的必要路径；
若把 `FAILED` 也当作不可重入，一次网络超时就会永久卡住该步骤。

**为什么 `PENDING` 要抛冲突而非等待**：单进程 MVP 下并发的两个 attempt 属异常情况；
显式冲突比隐式等待更容易暴露调度 bug。生产多副本时可将 `expires_at` 与等待超时结合
（字段已预留，MVP 未启用）。

---

## 4. `execute_once` 封装与 tool 步骤集成

`IdempotencyManager.execute_once(key, operation)`：

```python
existing = await acquire(key)        # 1. 抢占或命中
if existing: return existing.output_json   # 2. 命中直接返回（无副作用）
try:
    result = await operation()       # 3. 执行真实副作用
except Exception as exc:
    await fail(key, str(exc))        # 4. 失败可重试
    raise
await commit(key, result)            # 5. 提交缓存
return result
```

`ToolStepExecutor` 的集成点（`params.idempotent` 默认 `true`）：

1. 渲染参数 `args`（模板变量）；
2. 若开启幂等且注入了 manager：`make_key` → `acquire`；
3. **命中 `COMPLETED`**：直接返回 `{**output, "idempotency_hit": True}`，
   并写一条 `workflow_step` Trace（`attrs.idempotency_hit=true`）便于观测；
4. 未命中：执行本地工具或 HTTP 调用；
5. 成功 → `commit(key, result)`；失败 → `fail(key, error)` 后按 `StepExecutionError`
   抛出（由执行器决定是否重试）。

关闭幂等的场景：`idempotent: false`（例如"纯查询"或"确实允许重复的副作用"），
此时不占用 `idempotency_records` 表。

---

## 5. 与恢复/重试的交互（时序）

```
重试（同一步骤，参数不变）：
  key = idem_run_s1_<digest>
  attempt0: acquire → PENDING → 失败 → fail → FAILED
  attempt1: acquire → 重新抢占 → 成功 → commit → COMPLETED
  attempt2（若重复触发）: acquire → COMPLETED → 直接返回缓存（无 HTTP 调用）

崩溃恢复（孤儿步骤）：
  进程在 attempt0 执行中 kill（外部可能已生效）
  重启: acquire(key)
    ├─ 键为 PENDING（崩溃前 acquire 了但没 commit）
    │    → 抛 ConflictError（需要人工/超时介入，MVP 中视为需重跑）
    └─ 键为 COMPLETED → 直接复用缓存，不再调用外部
  RecoveryManager.decide_orphan_action 正是基于 check(key) 做这一判断
```

**已知不完美**：若崩溃发生在"外部副作用已生效但 `commit` 未落库"之间，
键停在 `PENDING`。MVP 的处理是把它当冲突（需要恢复流程重跑或人工确认）；
严格方案需要外部系统支持幂等键查询（如支付网关的 idempotency key 查询接口），
属于后续迭代。

---

## 6. 与 Trace 的配合

每次 tool 步骤都会写 `workflow_step` 事件，`attrs` 携带：

```json
{
  "run_id": "run_…", "step_id": "create_order", "step_type": "tool", "attempt": 0,
  "idempotency_hit": true, "key": "idem_run_…_create_order_a1b2c3d4e5f6",
  "tool": "add"
}
```

这样在跨层 Trace 树里能一眼看出"这次调用是真实副作用还是缓存命中"，
L5 评测归因时不会把命中误判为"重复扣费"。

---

## 7. 与 `ARCHITECTURE.md` §3.3 的一处修正

原架构文档举例"幂等键 = `idem_<run_id>_<step_id>_<attempt>`"。实施中改为
**不含 attempt**（`idem_<run_id>_<step_id>_<参数摘要>`），理由：

- 含 `attempt` 时，重试必然产生新键 → 每次重试都重新执行副作用 → **幂等失效**；
- 幂等键的本质是"业务动作标识"，attempt 是"尝试次数"，语义不同层级。

若某步骤确实需要"每次重试都重新执行"（例如竞态抢锁），应显式设置
`params.idempotent: false`，而不是靠 attempt 区分键。

---

## 8. 已知取舍

1. **摘要截断 12 位**：SHA-256 取前 12 hex（48 bit）足够避免同 run 同 step 内碰撞；
   若需要更强唯一性可在 `make_key` 上调长度。
2. **过期清理未实现**：`expires_at` 字段已预留，但没有后台清理任务；
   长期运行需加 TTL 清理（如按 `created_at` 定期删除已完成记录）。
3. **幂等作用域是共享 PostgreSQL + Redis**：跨 L3 实例共享幂等性依赖同一 PG（`l3.idempotency_records`）与 Redis 响应缓存
   （`aicoding:l3:idem:*`）；Redis 不可用时降级为仅 PG 记录并打 `event=degrade` 日志。
4. **自定义本地工具默认也受幂等保护**：通过 `ToolStepExecutor(tools={...})` 注入的工具
   未显式声明"纯查询"时会写 `idempotency_records`，需要时可设 `idempotent: false`。
