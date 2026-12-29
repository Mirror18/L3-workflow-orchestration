# L3 工作流编排 · 数据库设计（PostgreSQL schema `l3`）

> 事实清单，DDL 真相源为 `migrations/V1–V4`（Flyway 管理，schema `l3`）；
> 原理与 Checkpoint 语义见 [`../explanation/persistence.md`](../explanation/persistence.md)。
> 运行库核对日期：2026-12-29（13 张表、0 个 `jsonb` 列）。

## 1. 概览

| 项 | 值 |
|---|---|
| 数据库 | PostgreSQL 17，共享库 `aicoding`，schema `l3` |
| 访问方式 | `workflow_engine/store/postgres.py:PostgresStore`（`asyncpg` 连接池 min 1 / max 10，`search_path=l3,public`） |
| 迁移 | `V1__init_schema.sql`、`V2__remove_jsonb_normalize_workflow_dag.sql`、`V3__workflow_graph_detail_columns.sql`、`V4__scope_workflow_graph_keys_by_workflow.sql` |
| 表数 | 13：`workflows`、`workflow_metadata`、`workflow_nodes`、`workflow_edges`、`workflow_node_io`、`workflow_node_branches`、`workflow_runs`、`workflow_run_variables`、`step_runs`、`approvals`、`approval_payload_items`、`idempotency_records`、`schedules` |
| 存储入口 | `store/__init__.py:create_store(database_url)` 仅接受 PostgreSQL（SQLite 驱动已移除） |
| 共享状态 | Redis：步骤幂等响应缓存 `aicoding:l3:idem:*`（缓存失败时降级为仅 PG 记录） |

## 2. ER 与职责

```
workflows (1) ──< (N) workflow_nodes (workflow_id, node_id)
workflows (1) ──< (N) workflow_edges
workflow_nodes (1) ──< (N) workflow_node_io (workflow_id, node_id)
workflow_nodes (1) ──< (N) workflow_node_branches (workflow_id, node_id)
workflows (1) ──< (N) workflow_metadata (workflow_id, meta_key)

workflows (1) ──< (N) workflow_runs              workflow_id（逻辑外键）
workflow_runs (1) ──< (N) workflow_run_variables (run_id, var_key)
workflow_runs (1) ──< (N) step_runs              run_id（逻辑外键，索引 idx_step_runs_run）
workflow_runs (1) ──< (N) approvals              run_id（逻辑外键）
approvals (1) ──< (N) approval_payload_items     (approval_id, item_key)
workflow_runs (1) ?─< (N) idempotency_records    run_id（可空）
workflows (1) ──< (N) schedules                  workflow_id（逻辑外键）
```

| 表 | 职责 |
|---|---|
| `workflows` | DSL 主表（`id`/`name`/`version`/`description`/`start_step`/`created_at`/`updated_at`） |
| `workflow_nodes` | 工作流图节点（主键 `(workflow_id, node_id)`，含 `node_type`、`model_name`、`prompt_template`、`action_target`、`expression`、重试与退避列、`next_step`/`reject_target`/`branch_id` 等） |
| `workflow_edges` | 分支边（`source_node_id` → `target_node_id`、`condition_expr`；目标节点允许动态跳转，故不做 FK） |
| `workflow_node_io` | 节点 `params` / `input` 键值子表（`direction`、`item_key`、`item_type`、`item_value`，主键 `(workflow_id, node_id, direction, item_key)`） |
| `workflow_node_branches` | parallel 节点的分支容器（主键 `(workflow_id, branch_id)`） |
| `workflow_metadata` | 工作流附加元数据键值表（`workflow_id` + `meta_key`） |
| `workflow_runs` | 运行实例：`run_id`、`workflow_id`、`workflow_name`、`status`、`current_step`、`error`、`trace_id`、时间戳 |
| `workflow_run_variables` | 运行上下文键值表（`run_id` + `var_key` + `var_type` + `var_value`，强类型编码，替代 `context_json`） |
| `step_runs` | 每步运行记录（`input_summary` / `output_summary`，多次重试 `attempt` 聚合在同一行） |
| `approvals` | HITL 审批请求（`action_code` / `target_resource` / `reason` 平铺列） |
| `approval_payload_items` | 审批上下文键值子表（替代 `payload_json`） |
| `idempotency_records` | 幂等键生命周期（`status`、`cached_response` 可空、`expires_at`） |
| `schedules` | Cron 调度（`cron_expr`、`is_active`、`target_workflow_args`、`schedule_tag`、`last_run_at`/`next_run_at`） |

## 3. 迁移与关系化

- **V2**：移除 `workflows.spec_json`、`workflow_runs.context_json/spec_json`、`step_runs.input_json/output_json`、
  `approvals.payload_json`、`schedules.input_json`、`idempotency_records.output_json` 等 JSONB 列；
  拆出 `workflow_nodes` / `workflow_edges` / `workflow_run_variables`，其余改平铺列。
- **V3**：补齐工作流图细节（`workflow_metadata`、`workflow_node_branches`、`workflow_node_io`、
  审批明细 `approval_payload_items`、重试/退避/分支/顺序列）。
- **V4**：图主键按 `workflow_id` 作用域化：`workflow_nodes` 主键改 `(workflow_id, node_id)`，
  `workflow_node_io` 增加 `workflow_id` 并改复合主键/外键，`workflow_node_branches` 改 `(workflow_id, branch_id)`；
  修复不同工作流同名步骤（如 L4 的 `execute_profile`）注册冲突。
- 对外 `WorkflowSpec` 由 `PostgresStore` 从 `workflows + workflow_nodes + workflow_edges + workflow_node_io + workflow_node_branches + workflow_metadata`
  聚合回原 dict；`run.context` 从 `workflow_run_variables` 重建。DB 无 JSONB 列，兼容只在仓储层边界。
- 说明：`workflow_runs` 不再保存 DSL 快照（V2 已删除 `spec_json`）；`get_run` 按 `workflow_id` 读取当前工作流定义。

## 4. 索引与枚举

- 显式二级索引：`idx_step_runs_run(step_runs.run_id)`、`idx_workflow_nodes_wf(workflow_nodes.workflow_id)`、
  `idx_workflow_edges_src(workflow_edges.source_node_id)`、`idx_workflow_branches_node(workflow_node_branches.node_id)`、
  `idx_workflow_run_vars_run(workflow_run_variables.run_id)`；另有唯一约束 `(workflow_id, node_name)`。
- 枚举：

| 枚举 | 取值 | 定义位置 |
|---|---|---|
| `RunStatus`（`workflow_runs.status`） | `PENDING` / `RUNNING` / `SUSPENDED` / `COMPLETED` / `FAILED` / `CANCELLED` | `models/execution.py` |
| `StepStatus`（`step_runs.status`） | `PENDING` / `RUNNING` / `WAITING_APPROVAL` / `COMPLETED` / `FAILED` / `REJECTED` / `SKIPPED` | `models/execution.py` |
| `ApprovalDecision`（`approvals.decision`） | `approve` / `reject`（未决策为 `NULL`） | `models/approval.py` |
| `IdempotencyStatus`（`idempotency_records.status`） | `PENDING` / `COMPLETED` / `FAILED` | `models/idempotency.py` |

## 5. Checkpoint 事务语义

`WorkflowStore.checkpoint(run, step_run)`：**同一事务内**写 `step_runs` / `workflow_run_variables` 并更新 `workflow_runs`；
`UPDATE workflow_runs ... WHERE run_id=$1` 命中 0 行时 `rollback` 并抛 `NotFoundError`，防止向不存在的 run 写 checkpoint 的静默假成功；
原子性保证「步骤已完成」与「输出对下游可见」绑定为同一事实。

设计原因（上下文键值化、`attempt` 聚合一行、崩溃恢复推断）见 [`../explanation/persistence.md`](../explanation/persistence.md)。

## 6. 保留与清理建议

- Trace 另写 `$AICODING_TRACE_DIR/trace.jsonl`（`file` 模式）或 PG `traces.spans` + `traces.span_attributes`（`db` 模式），
  清空 Trace 不影响恢复（持久化是事实，Trace 是观测）。
- 长期运行可按 `created_at` / `finished_at` 归档超过 90 天的终态 `workflow_runs` 及其 `step_runs` / `approvals`；
  `idempotency_records` 可按 `expires_at` 清理过期行；`schedules` 为配置类数据，不随运行记录清理。
- 无自动清理任务；Schema 变更通过 `migrations/V*.sql` 新增 Flyway 迁移，由 `scripts/db-migrate.sh` 统一执行。
