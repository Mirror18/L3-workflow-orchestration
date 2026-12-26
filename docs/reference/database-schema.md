# L3 工作流编排 · 数据库设计（SQLite + PostgreSQL）

> 事实清单，DDL 真相源为 `workflow_engine/store/sqlite.py:SCHEMA` 与 `workflow_engine/store/postgres.py:SCHEMA_STATEMENTS`；
> 原理与 Checkpoint 语义见 [`../explanation/persistence.md`](../explanation/persistence.md)。
> 审查日期：2026-12-27。

## 1. 概览

| 项 | SQLite | PostgreSQL |
|---|---|---|
| 实现 | `store/sqlite.py:SQLiteStore`（`aiosqlite`） | `store/postgres.py:PostgresStore`（`asyncpg` 连接池 min 1 / max 10） |
| 连接 | 单连接（`file:<path>?cache=shared` 或 `:memory:`），并发写序列化 | 多连接、真实并发事务 |
| JSON 列 | `TEXT` + `json.dumps/loads` | `JSONB`（`$x::jsonb` 参数化） |
| 布尔列 | `INTEGER NOT NULL DEFAULT 1` | `BOOLEAN NOT NULL DEFAULT TRUE` |
| 事务 | 单连接 `commit`/`rollback` | `async with conn.transaction():` |
| 建表 | `executescript(SCHEMA)` | 逐条 `CREATE TABLE IF NOT EXISTS` |
| 统一接口 | `store/base.py:WorkflowStore`（ABC，25 个抽象方法） | 同左；`create_store(database_url)` 按 URL 前缀选实现 |
| 迁移方式 | `CREATE TABLE IF NOT EXISTS`，**无 alembic / 迁移框架** | 同左 |

## 2. ER 与职责

```
workflows (1) ──< (N) workflow_runs              workflow_id（逻辑外键）
workflow_runs (1) ──< (N) step_runs              run_id（逻辑外键，索引 idx_step_runs_run）
workflow_runs (1) ──< (N) approvals              run_id（逻辑外键）
workflow_runs (1) ?─< (N) idempotency_records    run_id（可空）
workflows (1) ──< (N) schedules                  workflow_id（逻辑外键）
```

| 表 | 职责 |
|---|---|
| `workflows` | DSL 定义持久化（API 注册的最新版本） |
| `workflow_runs` | 运行实例、全局 `context_json`、恢复定位点 `current_step`、启动时 DSL 快照 `spec_json` |
| `step_runs` | 每步运行记录；多次重试 `attempt` 聚合在同一行（`ON CONFLICT DO UPDATE`） |
| `approvals` | HITL 审批请求、决策、评论与审批人 |
| `idempotency_records` | 副作用幂等键与结果缓存 |
| `schedules` | Cron 调度登记与下次触发时间 |

## 3. 双 DDL 对照

建表顺序与列集合两边一致，仅 JSON/BOOLEAN 类型与默认值写法不同。

### 3.1 `workflows`

| 列 | SQLite | PostgreSQL | 说明 |
|---|---|---|---|
| `id` | `TEXT PRIMARY KEY` | `TEXT PRIMARY KEY` | 工作流 ID |
| `name` | `TEXT NOT NULL` | 同左 | 名称 |
| `version` | `TEXT NOT NULL` | 同左 | 版本 |
| `spec_json` | `TEXT NOT NULL` | `JSONB NOT NULL` | DSL 最新定义 |
| `created_at` / `updated_at` | `TEXT NOT NULL` | 同左 | UTC ISO 字符串 |

### 3.2 `workflow_runs`

| 列 | SQLite | PostgreSQL | 说明 |
|---|---|---|---|
| `run_id` | `TEXT PRIMARY KEY` | 同左 | `run_<hex>` |
| `workflow_id` | `TEXT NOT NULL` | 同左 | 所属工作流 |
| `workflow_name` | `TEXT` | 同左 | 名称快照（可空） |
| `status` | `TEXT NOT NULL` | 同左 | `RunStatus` 枚举 |
| `context_json` | `TEXT NOT NULL` | `JSONB NOT NULL DEFAULT '{}'::jsonb` | 全局上下文 |
| `current_step` | `TEXT` | 同左 | 当前恢复定位点 |
| `error` | `TEXT` | 同左 | 失败原因 |
| `trace_id` | `TEXT NOT NULL` | 同左 | 跨层 Trace 关联 |
| `spec_json` | `TEXT` | `JSONB` | **启动时 DSL 快照**（恢复/审批依据） |
| `created_at` | `TEXT NOT NULL` | 同左 | 创建时间 |
| `started_at` / `finished_at` | `TEXT` | 同左 | 起止时间 |

### 3.3 `step_runs`

| 列 | SQLite | PostgreSQL | 说明 |
|---|---|---|---|
| `step_run_id` | `TEXT PRIMARY KEY` | 同左 | 步骤运行 ID |
| `run_id` | `TEXT NOT NULL` | 同左 | 所属 run |
| `step_id` / `step_type` | `TEXT NOT NULL` | 同左 | DSL 步骤 ID / 类型 |
| `status` | `TEXT NOT NULL` | 同左 | `StepStatus` 枚举 |
| `attempt` | `INTEGER NOT NULL DEFAULT 0` | 同左 | 重试次数（同行聚合） |
| `input_json` | `TEXT NOT NULL` | `JSONB NOT NULL DEFAULT '{}'::jsonb` | 输入 |
| `output_json` | `TEXT NOT NULL` | `JSONB NOT NULL DEFAULT '{}'::jsonb` | 输出 |
| `error` / `next_step` | `TEXT` | 同左 | 错误 / 跳转目标 |
| `started_at` / `finished_at` | `TEXT` | 同左 | 起止时间 |

### 3.4 `approvals`

| 列 | SQLite | PostgreSQL | 说明 |
|---|---|---|---|
| `approval_id` | `TEXT PRIMARY KEY` | 同左 | 审批 ID |
| `run_id` / `step_id` | `TEXT NOT NULL` | 同左 | 关联 run 与步骤 |
| `title` / `prompt` | `TEXT` | 同左 | 审批标题与提示 |
| `payload_json` | `TEXT NOT NULL` | `JSONB NOT NULL DEFAULT '{}'::jsonb` | 审批上下文 |
| `decision` | `TEXT` | 同左 | `approve` / `reject` |
| `comment` / `approver` | `TEXT` | 同左 | 决策说明与审批人 |
| `created_at` | `TEXT NOT NULL` | 同左 | 创建时间 |
| `resolved_at` | `TEXT` | 同左 | 决策时间 |

### 3.5 `idempotency_records`

| 列 | SQLite | PostgreSQL | 说明 |
|---|---|---|---|
| `idempotency_key` | `TEXT PRIMARY KEY` | 同左 | 幂等键 |
| `run_id` / `step_id` | `TEXT` | 同左 | 可空关联 |
| `status` | `TEXT NOT NULL` | 同左 | `PENDING` / `COMPLETED` / `FAILED` |
| `output_json` | `TEXT NOT NULL` | `JSONB NOT NULL DEFAULT '{}'::jsonb` | 缓存的副作用输出 |
| `error` | `TEXT` | 同左 | 错误信息 |
| `created_at` | `TEXT NOT NULL` | 同左 | 创建时间 |
| `expires_at` | `TEXT` | 同左 | 过期时间 |

### 3.6 `schedules`

| 列 | SQLite | PostgreSQL | 说明 |
|---|---|---|---|
| `schedule_id` | `TEXT PRIMARY KEY` | 同左 | 调度 ID |
| `workflow_id` / `cron_expr` | `TEXT NOT NULL` | 同左 | 工作流与 cron 表达式 |
| `is_active` | `INTEGER NOT NULL DEFAULT 1` | `BOOLEAN NOT NULL DEFAULT TRUE` | 是否启用 |
| `input_json` | `TEXT NOT NULL` | `JSONB NOT NULL DEFAULT '{}'::jsonb` | 触发输入 |
| `last_run_at` / `next_run_at` | `TEXT` | 同左 | 上次/下次触发时间 |
| `created_at` | `TEXT NOT NULL` | 同左 | 创建时间 |

## 4. 索引现状与取舍

**全库仅 1 个显式二级索引**（双实现一致）：

```sql
CREATE INDEX IF NOT EXISTS idx_step_runs_run ON step_runs(run_id);
```

其他查询按主键（单表读取/更新）或小表全扫描完成：
`workflow_runs` 与 `workflows` 按主键定位；`approvals` / `idempotency_records` / `schedules`
按主键或按 `run_id` / `workflow_id` 的小结果集扫描；MVP 数据量与 `max_steps_per_run=1000` 下可接受。
若后续放大规模，优先为 `workflow_runs(workflow_id, status)`、`approvals(run_id)`、
`schedules(is_active, next_run_at)`、`idempotency_records(status, expires_at)` 补索引。

## 5. 字段枚举

| 枚举 | 取值 | 定义位置 |
|---|---|---|
| `RunStatus`（`workflow_runs.status`） | `PENDING` / `RUNNING` / `SUSPENDED` / `COMPLETED` / `FAILED` / `CANCELLED` | `models/execution.py` |
| `StepStatus`（`step_runs.status`） | `PENDING` / `RUNNING` / `WAITING_APPROVAL` / `COMPLETED` / `FAILED` / `REJECTED` / `SKIPPED` | `models/execution.py` |
| `ApprovalDecision`（`approvals.decision`） | `approve` / `reject`（未决策为 `NULL`） | `models/approval.py` |
| `IdempotencyStatus`（`idempotency_records.status`） | `PENDING` / `COMPLETED` / `FAILED` | `models/idempotency.py` |

## 6. Checkpoint 事务语义

`WorkflowStore.checkpoint(run, step_run)`：**同一事务内**写 `step_runs` 并更新 `workflow_runs`。

- PostgreSQL：`async with conn.transaction():` 内 `UPDATE/INSERT step_runs` + `UPDATE workflow_runs`；
- SQLite：`INSERT step_runs ... ON CONFLICT DO UPDATE` + `UPDATE workflow_runs`，然后检查 `rowcount == 0`；
- `rowcount == 0` / 更新命中 0 行 → `rollback` + 抛 `NotFoundError`，防止向不存在的 run 写 checkpoint 的静默假成功；
- 原子性保证「步骤已完成」与「输出对下游可见（`context_json`）」绑定为同一事实。

设计原因（`spec_json` 快照、`attempt` 聚合一行、崩溃恢复推断）见 [`../explanation/persistence.md`](../explanation/persistence.md)。

## 7. 保留与清理建议

- SQLite 文件库与 `tmp/smoke_wf.db` 属本地运行态数据；Trace 另写 `$AICODING_TRACE_DIR/trace.jsonl`，
  清空 Trace 不影响恢复（持久化是事实，Trace 是观测）。
- 长期运行可按 `created_at` / `finished_at` 归档超过 90 天的终态 `workflow_runs` 及其 `step_runs` / `approvals`；
  `idempotency_records` 可按 `expires_at` 清理过期行；`schedules` 为配置类数据，不随运行记录清理。
- 无自动清理任务、无迁移框架：Schema 变更需手写迁移脚本并同步 `sqlite.py` 与 `postgres.py` 两处 DDL。
