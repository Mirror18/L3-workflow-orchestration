# Durable 持久化与 Checkpoint 机制

> 对应实现：`workflow_engine/store/`（`base.py` / `sqlite.py` / `postgres.py`）、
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

## 2. 数据模型（6 张表）

与 `ARCHITECTURE.md` §4 完全一致：

| 表 | 关键列 | 作用 |
|---|---|---|
| `workflows` | `id, name, version, spec_json, created_at, updated_at` | DSL 定义持久化（API 注册） |
| `workflow_runs` | `run_id, workflow_id, status, context_json, current_step, error, trace_id, spec_json, started_at, finished_at` | 运行实例与恢复定位点 |
| `step_runs` | `step_run_id, run_id, step_id, step_type, status, attempt, input_json, output_json, error, next_step, started_at, finished_at` | 每步运行记录（含重试 attempt） |
| `approvals` | `approval_id, run_id, step_id, title, prompt, payload_json, decision, comment, approver, created_at, resolved_at` | HITL 审批请求与决策 |
| `idempotency_records` | `idempotency_key, run_id, step_id, status, output_json, error, created_at, expires_at` | 副作用幂等键与结果缓存 |
| `schedules` | `schedule_id, workflow_id, cron_expr, is_active, input_json, last_run_at, next_run_at, created_at` | Cron 调度登记 |

### 为什么 `spec_json` 同时存在 `workflows` 与 `workflow_runs`

- `workflows` 的 `spec_json` 是**最新定义**（可被 API 覆盖更新）；
- `workflow_runs.spec_json` 是**运行时的快照**——恢复与审批决策必须依据"启动时的那份 DSL"，
  否则定义被改成不兼容版本后，正在跑的运行会跳到不存在的步骤。
  这是 Durable 语义里最容易被忽略的一点：**运行记录必须自带定义快照**。

### 为什么 `step_runs` 把多次 attempt 聚合在一行

`attempt` 递增、同一 `step_run_id` 走 `ON CONFLICT DO UPDATE`：

- `GET /v1/runs/{run_id}` 直接返回"每步最新状态 + 重试次数"，无需客户端聚合；
- 幂等键把不同 attempt 关联到同一副作用（见 `idempotency.md`）；
- 代价是丢失"中间失败 attempt 的历史输出"——MVP 阶段可接受，日志可从 Trace 追溯。

---

## 3. 双驱动（PostgreSQL 主 + SQLite 沙箱）

| 维度 | PostgreSQL（`postgres.py`） | SQLite（`sqlite.py`） |
|---|---|---|
| 驱动 | `asyncpg` 连接池（min 1 / max 10） | `aiosqlite` |
| JSON | `JSONB`（`$x::jsonb` 参数化） | `TEXT` + `json.dumps/loads` |
| 事务 | `async with conn.transaction():` 显式事务 | 单连接 + `commit/rollback` |
| 建表 | 逐条 `CREATE TABLE IF NOT EXISTS` | `executescript(SCHEMA)` |
| 生产语义 | 支持并发多连接、真实并发写 | 单文件、单连接，绝对顺序 |
| 用途 | 生产 / Durable 验收 | 单测与本地单机（0 外部依赖） |

统一接口由 `WorkflowStore`（`store/base.py`，`ABC`）约束：25 个抽象方法覆盖
workflows / runs / step_runs / approvals / idempotency / schedules 六类；
`create_store(database_url)` 按 URL 前缀返回实现。

**为什么保留两个实现而不是"只用 PG"**：

- `BOUNDARY.md` 要求"单测零外部依赖秒级跑完"，PG 需要容器与连接串；
- 二者共用同一套模型与同一套测试（`tests/test_store.py` 中 PG 用例以
  `AICODING_TEST_POSTGRES_URL` 为条件开关）；
- 抽象层迫使 SQL 语义差异被显式处理（如 `BOOLEAN` vs `INTEGER`、`JSONB` vs `TEXT`），
  避免"只在 PG 上跑得通"的隐性耦合。

---

## 4. Checkpoint 原子性

`WorkflowStore.checkpoint(run, step_run)` 的语义：**同一事务内**写入步骤记录并更新运行实例。

```python
# PostgreSQL
async with conn.transaction():
    if step_run: UPDATE/INSERT step_runs ...
    UPDATE workflow_runs SET status, context_json, current_step, error, started_at, finished_at
    # 命中 0 行 → raise NotFoundError（防止向不存在的 run 写 checkpoint）

# SQLite
if step_run: INSERT step_runs ... ON CONFLICT DO UPDATE
UPDATE workflow_runs ... ; rowcount == 0 → rollback + NotFoundError
commit()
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
- **Trace 是"观测"**：`$AICODING_TRACE_DIR/trace.jsonl` 追加 15 字段标准事件
  （`workflow_run` / `workflow_step` / `approval` / `llm` / `tool` / `agent_run`）。

两者不是同一份数据：清空 Trace 不影响恢复；Trace 用于跨层串联（L5 评测按 `trace_id`
聚合整棵树）。`trace_id` 存在 `workflow_runs` 里，所以恢复后的事件仍共享同一 `trace_id`。

---

## 7. 已知取舍

1. **无迁移框架**：建表用 `CREATE TABLE IF NOT EXISTS`，无 `alembic`；
   Schema 变更需手工迁移脚本（MVP 阶段表结构稳定）。
2. **无分布式租约锁**：单进程 worker；若多副本同时 `resume` 同一 run 会产生竞争，
   需要 run 级 `SELECT ... FOR UPDATE` 或租约表（不在 MVP 内）。
3. **context 全量 JSON 重写**：每次 Checkpoint 覆写整个 `context_json`；
   步骤数很多（>1000）时体积增长，MVP 的 `max_steps_per_run=1000` 已设上限。
4. **SQLite 为单连接**：并发写会被序列化；测试环境足够，生产请用 PostgreSQL。
