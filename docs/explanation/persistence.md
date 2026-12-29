# Durable 持久化与 Checkpoint 机制

> 对应实现：`workflow_engine/store/`（`base.py` / `postgres.py` / `relational.py`）、
> `workflow_engine/models/execution.py`。本文解释「为什么这样持久化」「崩溃时刻状态如何推断」。

---

## 1. 问题定义：什么才算 Durable

一次 Agent 运行若只存在于内存，进程被 kill 后全部进度归零。要让执行「可再生」，
需要满足三个条件：

1. **可定位**：重启后知道"上一次执行到哪一步"；
2. **可跳过**：已完成的步骤不重复执行（避免重复副作用）；
3. **可续跑**：未完成的步骤能从正确的输入继续（上游输出可从库中回填）。

L3 的答案是：**Step-level 原子 Checkpoint**——步骤级状态与全局上下文写在同一事务里，
运行实例的 `current_step` 与 `context` 随每次 Checkpoint 推进。

---

## 2. 数据模型（PostgreSQL `l3` schema，13 张表）

与 `ARCHITECTURE.md` §4 完全一致；完整列与索引见 [`../reference/database-schema.md`](../reference/database-schema.md)：

| 表 | 关键列 | 作用 |
|---|---|---|
| `workflows` | `id, name, version, description, start_step, created_at, updated_at` | DSL 主表 |
| `workflow_nodes` / `workflow_edges` / `workflow_node_io` / `workflow_node_branches` / `workflow_metadata` | 图结构（主键 `(workflow_id, node_id)` 等） | 工作流图定义与节点参数/输入映射 |
| `workflow_runs` | `run_id, workflow_id, workflow_name, status, current_step, error, trace_id, created_at, started_at, finished_at` | 运行实例与恢复定位点 |
| `workflow_run_variables` | `run_id, var_key, var_type, var_value` | 运行上下文键值表（替代 `context_json`） |
| `step_runs` | `step_run_id, run_id, step_id, step_type, status, attempt, input_summary, output_summary, error, next_step, started_at, finished_at` | 每步运行记录（含重试 attempt） |
| `approvals` / `approval_payload_items` | 审批决策与上下文键值 | HITL 审批请求与决策 |
| `idempotency_records` | `idempotency_key, run_id, step_id, status, cached_response, error, created_at, expires_at` | 副作用幂等键（响应缓存走 Redis `aicoding:l3:idem:*`） |
| `schedules` | `schedule_id, workflow_id, cron_expr, is_active, target_workflow_args, schedule_tag, last_run_at, next_run_at, created_at` | Cron 调度登记 |

### 为什么执行上下文拆到 `workflow_run_variables`

原 `workflow_runs.context_json`（JSONB）在 V2 拆成强类型键值表（`var_key / var_type / var_value`），
仓储层 `_load_run_context` / `_save_run_context` 聚合成 `WorkflowRun.context` dict；好处是可按变量查询与索引，
同时对外模型形状不变。

### 为什么 `step_runs` 把多次 attempt 聚合在一行

`attempt` 递增、同一 `step_run_id` 走 `ON CONFLICT DO UPDATE`：

- `GET /v1/runs/{run_id}` 直接返回"每步最新状态 + 重试次数"，无需客户端聚合；
- 幂等键把不同 attempt 关联到同一副作用（见 `idempotency.md`）；
- 代价是丢失"中间失败 attempt 的历史输出"——MVP 阶段可接受，日志可从 Trace 追溯。

### 关于运行期 DSL 快照（现状说明）

`workflow_runs` 在 V2 已删除 `spec_json` 列，不再保存启动时的 DSL 快照；`PostgresStore._row_to_run`
按 `workflow_id` 读取当前工作流定义并填回 `WorkflowRun.spec_json`（边界字段保留，便于 API 与恢复路径使用）。
因此恢复/审批依据的是**当前定义**而非启动时快照——若在工作流运行期间修改定义，可能出现步骤不匹配；
需要不可变快照时，应在 `workflow_metadata` 或新表补快照存储并恢复该语义。

---

## 3. 单一驱动（PostgreSQL `l3` schema）

| 维度 | 当前实现（`store/postgres.py`） |
|---|---|
| 驱动 | `asyncpg` 连接池（min 1 / max 10） |
| 编码 | 平铺列 + 键值子表（`workflow_run_variables` / `workflow_node_io` / `approval_payload_items`），无 `jsonb` 列 |
| 事务 | `async with conn.transaction():` 显式事务 |
| 迁移 | Flyway `migrations/V1–V4`（`scripts/db-migrate.sh` 统一执行）；测试 schema `l3_test` 按同一批 SQL 重建 |
| 入口 | `store/__init__.py:create_store(database_url)` 仅接受 PostgreSQL URL；SQLite 驱动已移除 |

统一接口由 `WorkflowStore`（`store/base.py`，`ABC`）约束：覆盖 workflows / runs / step_runs / approvals /
idempotency / schedules 六类；Redis 仅用于幂等响应缓存（`aicoding:l3:idem:*`，不可用时降级并打 `event=degrade` 日志）。

---

## 4. Checkpoint 原子性

`WorkflowStore.checkpoint(run, step_run)` 的语义：**同一事务内**写入步骤记录并更新运行实例。

```python
async with conn.transaction():
    if step_run: UPDATE/INSERT step_runs ...
    UPDATE workflow_runs SET status, current_step, error, started_at, finished_at
    # 命中 0 行 → rollback + raise NotFoundError（防止向不存在的 run 写 checkpoint）
    _save_run_context(conn, run.run_id, run.context)   # 重写 workflow_run_variables
```

**为什么必须原子**：若步骤记录写了而 `context` 没写，恢复时会出现
"该步骤已完成但下游拿不到它的输出"——下游要么报变量缺失（失败），
要么用旧值算错结果（静默错误）。原子写入把"步骤已完成"与"输出已可见"绑定为同一事实。

**为什么 checkpoint 要校验 run 存在**：`UPDATE ... WHERE run_id=?` 命中 0 行在 SQL 层是
静默成功，若不校验会出现"checkpoint 返回成功但什么都没落库"的假成功。
实现里显式检查 `rowcount == 0` / `result.endswith("0")` 并抛 `NotFoundError`
（P1 阶段问题 3 的修复）。

---

## 5. 崩溃时刻的状态推断

设进程在第 N 步执行中被 kill，重启后库中现场为：

| 表 | 现场 |
|---|---|
| `workflow_runs` | `status=RUNNING`, `current_step=step_N`, `context` 含 step_1..step_{N-1} 输出 |
| `step_runs` | step_1..step_{N-1} 为 `COMPLETED`（各带 `next_step`）；step_N 为 `RUNNING`（孤儿） |

`RecoveryManager.analyze` 的推断：

```
completed   = {step_1..step_{N-1}}   # 终态 → 严格跳过
orphans     = [step_N]               # RUNNING → 重新评估
context     = run.context ∪ {已完成步骤输出}   # 只读回填，不重放历史
next_step   = 跳转链上第一个 ∉ completed 的步骤  == step_N
```

孤儿的两种处置（`decide_orphan_action`）：

1. **幂等键命中**（`COMPLETED`）：直接复用缓存输出，**不再执行**副作用；
2. **否则重跑**：重新进入该步骤，`attempt` 递增。

> 为什么"至少重启一次该步"是安全的：因为外部副作用由幂等键拦截（见 `idempotency.md`），
> 而引擎无法在崩溃后判断"副作用是否真的发生了"——除非外部系统支持查询。
> 用幂等键把判断交给"记录"而非"猜测"，是 Durable 的通用做法。

---

## 6. Trace 与持久化的关系

- **持久化是"事实"**：状态、输出、审批决策落在 `workflow_runs / step_runs / approvals`；
- **Trace 是"观测"**：`file` 模式向 `$AICODING_TRACE_DIR/trace.jsonl` 追加标准事件；`db` 模式直写 PG `traces.spans`/`traces.span_attributes`
  （`workflow_run` / `workflow_step` / `approval` / `llm` / `tool` / `agent_run`）。

两者不是同一份数据：清空 Trace 不影响恢复；Trace 用于跨层串联（L5 评测按 `trace_id`
聚合整棵树）。`trace_id` 存在 `workflow_runs` 里，所以恢复后的事件仍共享同一 `trace_id`。

---

## 7. 已知取舍

1. **Flyway 管理迁移**：`migrations/V1–V4` 由 `scripts/db-migrate.sh` 统一执行（无 `alembic`）；
   测试 schema `l3_test` 按同一批 SQL 重建。
2. **无分布式租约锁**：单进程 worker；若多副本同时 `resume` 同一 run 会产生竞争，
   需要 run 级 `SELECT ... FOR UPDATE` 或租约表（不在 MVP 内）。
3. **context 全量重写**：每次 Checkpoint 先 `DELETE` 再重插 `workflow_run_variables`；
   步骤数很多（>1000）时行数增长，MVP 的 `max_steps_per_run=1000` 已设上限。
4. **无运行期 DSL 快照**：`workflow_runs` 不存 `spec_json`（V2 已删），恢复读取当前工作流定义；
   若运行中更新定义需自行评估兼容性（见 §2 说明）。
